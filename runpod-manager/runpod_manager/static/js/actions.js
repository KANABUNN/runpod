// 画面の操作。送る前の確認と、結果の知らせ方をここにまとめる。

import { ApiError, accept, download, post, refresh } from './api.js';
import { goToField, paramsOf, readForm, serviceOf } from './forms.js';
import { openPreview } from './previews.js';
import { choosePlace, discardEmpty, writeTo } from './saving.js';
import { live, service, store, update } from './store.js';

const TOAST_SECONDS = { success: 6, info: 6, error: 12 };
let toastId = 0;

export function toast(tone, message) {
  const id = ++toastId;
  update((s) => {
    s.ui.toasts = [...s.ui.toasts.filter((t) => t.message !== message), { id, tone, message }].slice(-3);
  });
  setTimeout(() => dismissToast(id), TOAST_SECONDS[tone] * 1000);
}

export function dismissToast(id) {
  update((s) => {
    s.ui.toasts = s.ui.toasts.filter((t) => t.id !== id);
  });
}

// 失敗の知らせ方。確認画面を開いている間は、裏に隠れないようその中に出す
function report(message) {
  if (!store.ui.dialog) {
    toast('error', message);
    return;
  }
  update((s) => {
    s.ui.dialog = { ...s.ui.dialog, error: message };
  });
}

export const isPending = (name) => store.ui.pending.has(name);

// 操作を1つ送る。同じ操作の応答を待っている間は送らない（連打の対策）
export async function run(name, payload = {}, { quiet = false, key = name } = {}) {
  if (isPending(key)) return null;
  update((s) => {
    s.ui.pending.add(key);
    if (s.ui.dialog?.error && !quiet) s.ui.dialog = { ...s.ui.dialog, error: null };
  });
  try {
    const result = await post(name, payload);
    accept(result.state);
    return result;
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    if (!quiet) {
      // 初期化されていたら、次の更新で確認画面が閉じる。理由は、閉じても残るお知らせに出す
      if (error.code === 'RESET') toast('error', error.message);
      else report(error.message);
    }
    // 画面が古かった場合に備えて、最新の状態を取り直す
    await refresh();
    return null;
  } finally {
    update((s) => s.ui.pending.delete(key));
  }
}

// --- ダイアログ -------------------------------------------------------

export const openDialog = (dialog) =>
  update((s) => {
    s.ui.dialog = dialog;
  });

export const closeDialog = () => openDialog(null);

// --- AI ---------------------------------------------------------------

// 別のAIが動いていなければすぐ起動し、動いていれば確認画面を出す
export function requestStart(id) {
  const target = service(id);
  if (target.start_mode === 'switch' || target.start_mode === 'wait') {
    openDialog({ type: 'switch', target: id });
    return Promise.resolve(null);
  }
  return run('ai/start', { service: id });
}

export async function confirmSwitch(target, current, wait) {
  const result = await run('ai/start', { service: target, confirm_stop: current, wait });
  if (result) closeDialog();
}

// `interrupt` は、起動や返答の途中でも終えてよいと確かめた印（実モデル用だけ）
export async function confirmEnd(id, interrupt = false) {
  if (await run('ai/end', interrupt ? { service: id, interrupt } : { service: id })) closeDialog();
}

export const cancelReservation = () => run('reservation/cancel');

export function recover(action) {
  if (action === 'reconnect') return run('monitor/reconnect');
  if (action === 'recheck') return run('pod/recheck');
  return run('ai/recover', { action });
}

// 確認画面に出していたデモの番号と、消えてもよいと確認したファイルの版を送る。
// 確認した後に中身が変わったり、デモが初期化されたりしていれば、サーバーが断る
export async function confirmPodStop(instance, files) {
  const acknowledged = files.map(({ id, version }) => ({ id, version }));
  if (await run('pod/stop', { instance, acknowledged })) closeDialog();
}

// --- 処理 -------------------------------------------------------------

// いまの入力を確かめ、問題がなければ1件の依頼として送る。
// 送る値はこの時点で決まり、あとから入力や設定を変えても、送った依頼は変わらない
export async function submitForm(formId) {
  const key = `jobs/submit:${serviceOf(formId)}`;
  if (isPending(key)) return null;
  const read = readForm(formId);
  if (read.errors.length) {
    update((s) => {
      s.ui.forms[formId].tried = true;
    });
    goToField(formId, read.errors[0].spec.key);
    return null;
  }
  update((s) => {
    Object.assign(s.ui.forms[formId], { tried: false, refused: null });
    s.ui.pending.add(key);
  });
  try {
    const result = await post('jobs/submit', {
      service: serviceOf(formId),
      params: paramsOf(read),
      request_id: crypto.randomUUID(),
    });
    accept(result.state);
    return result;
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    update((s) => {
      s.ui.forms[formId].refused = { key: error.field, message: error.message };
    });
    if (error.field) goToField(formId, error.field);
    await refresh();
    return null;
  } finally {
    update((s) => s.ui.pending.delete(key));
  }
}

// --- ファイル ---------------------------------------------------------

const describe = (file) => ({ name: file.name, size: file.size });

// 選んだファイルは、名前とサイズだけを使う。中身はこのタブの中のプレビューにしか使わない。
// 実モデル用の会話でだけ、「送信」を押したときに中身を送れるよう、選んだファイルへの参照を持っておく
export function pickFile(file) {
  return file ? { ...describe(file), url: openPreview(file), ...(live ? { file } : {}) } : null;
}

export async function registerFiles(files) {
  for (const file of files) await run('files/register', describe(file), { key: `register:${file.name}` });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function during(key, task) {
  update((s) => s.ui.pending.add(key));
  try {
    return await task();
  } finally {
    update((s) => s.ui.pending.delete(key));
  }
}

// ブラウザーのダウンロードに渡す。保存できたかどうかは、ここからは分からない
function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// 保存先を選ぶ → 転送 → 受け取り → 書き込み → 結果の知らせ、の順に進める。
// 「手元に保存済み」にするのは、書き終えたことを確かめて知らせ、サーバーが版を照合した後だけ。
// 途中で失敗したり、画面を閉じたりした場合は、未保存の保護が続く
export async function saveFiles(ids) {
  const key = `save:${ids.join(',')}`;
  if (!ids.length || isPending(key) || isPending('choose-place')) return;
  // 保存先を選んでいる間に初期化されると、同じ番号が別のファイルを指す。押した時点のことを覚えておく
  const { instance, files } = store.server;
  const targets = files.filter((f) => ids.includes(f.id));
  const name = targets.length === 1 ? targets[0].name : bundleName();
  const saved = targets.some((f) => f.evacuation === 'saved');
  await during(key, async () => {
    const { handle, cancelled } = await during('choose-place', () => choosePlace(name));
    if (cancelled) {
      // 確認画面を開いている間は、お知らせが裏に隠れるので出さない
      if (!store.ui.dialog) toast('info', '保存を取り消しました。');
      return;
    }
    await exportTo(handle, { name, instance, ids, saved });
  });
}

// 前と同じ場所を選ぶと、ブラウザーはその時点で前の控えを空にする
const OLD_COPY = '前と同じ場所を選んだ場合、前に保存したファイルは残っていません。';

// いま「保存済み」のもの。初期化された後は、同じ番号が別のファイルを指すので数えない
function savedOne(instance, ids) {
  const { server } = store;
  if (server.instance !== instance) return undefined;
  return server.files.find((f) => ids.includes(f.id) && f.evacuation === 'saved');
}

async function exportTo(handle, { name, instance, ids, saved }) {
  // 保存先を選んでいる間に、ほかの画面が保存を終えていることもある
  const again = saved || Boolean(savedOne(instance, ids));
  const started = await run('files/export', { instance, files: ids }, { key: `export:${ids.join(',')}` });
  if (!started) {
    if (handle) {
      await discardEmpty(handle);
      if (again || savedOne(instance, ids)) distrustCopies(instance, ids);
    }
    return;
  }
  const { transfer } = started.data;
  try {
    await untilReady(transfer, instance);
    const blob = await download(`files/export?id=${encodeURIComponent(transfer)}&download`);
    if (handle) await writeTo(handle, blob);
    else saveBlob(blob, name);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    if (handle) await discardEmpty(handle);
    // 初期化や期限切れで、サーバーがもう待っていなければ知らせない
    if (store.server.transfers.some((t) => t.id === transfer)) {
      await run('files/failed', { transfer }, { quiet: true, key: `result:${transfer}` });
    }
    const now = again ? '「未保存」に戻しました。' : 'ファイルは未保存のままです。';
    const lost = again && handle ? OLD_COPY : '';
    report(`${error.message}${error.code === 'RESET' ? '' : now}${lost}`);
    return;
  }
  const outcome = handle ? 'files/saved' : 'files/unconfirmed';
  const result = await run(outcome, { transfer }, { quiet: true, key: `result:${transfer}` });
  if (!result) {
    const done = handle ? '保存先への書き込みは終わりましたが' : 'ブラウザーのダウンロードには渡しましたが';
    report(`${done}、管理画面に記録できませんでした。「ファイル」の画面で、いまの状態を確かめてください。`);
  } else if (handle) {
    tellSaved(handle.name, ids, result);
  }
}

// 保存先で付けた名前は、サーバーへは送らず、ここから知らせる。フォルダーの場所は、ブラウザーが教えない
function tellSaved(place, ids, { data: { updated }, state }) {
  if (updated.length < ids.length) toast('success', `手元の「${place}」に保存しました。`);
  if (!updated.length) return;
  const names = state.files
    .filter((f) => updated.includes(f.id))
    .map((f) => (f.kind === 'conversation' ? '会話履歴' : f.name));
  toast(
    'info',
    `${names.join('、')}は、保存している間に更新されました。手元の「${place}」に入っているのは更新前の内容です。`
      + 'いまの内容は未保存なので、残す場合はもう一度保存してください。',
  );
}

// 転送を始められれば、サーバーが前の「保存済み」を取り消す。始められなかったときは、
// 操作できるようになり次第、ここから「未保存」に戻す。初期化された後なら、戻すものはもうない
async function distrustCopies(instance, ids) {
  report(savedOne(instance, ids) ? `${OLD_COPY}「未保存」に戻すので、もう一度保存してください。` : OLD_COPY);
  while (savedOne(instance, ids)) {
    const { id } = savedOne(instance, ids);
    if (!store.server.pod.blocked_reason) {
      await run('files/evacuation', { instance, file: id, needed: true }, { quiet: true, key: `needed:${id}` });
    }
    await sleep(500);
  }
}

async function untilReady(transfer, instance) {
  for (;;) {
    const { server } = store;
    if (server.instance !== instance) {
      throw new ApiError('RESET', '管理画面が最初の状態に戻ったため、保存を中断しました。');
    }
    const now = server.transfers.find((t) => t.id === transfer);
    if (server.known && !now) throw new ApiError('EXPIRED', 'ファイルを受け取れませんでした。');
    if (server.known && now.ready) return;
    await sleep(150);
  }
}

function bundleName() {
  const at = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const date = `${at.getFullYear()}${pad(at.getMonth() + 1)}${pad(at.getDate())}`;
  return `デモ結果_まとめ_${date}-${pad(at.getHours())}${pad(at.getMinutes())}${pad(at.getSeconds())}.zip`;
}

// --- 利用者の操作の通知 -----------------------------------------------

let lastActivity = 0;

// 文字入力やクリックがあったことを、間隔を空けて知らせる。試験ツールの操作は数えない。
// 実モデル用には自動停止がないので、知らせない
export function noteActivity(event) {
  if (live) return;
  if (event.target instanceof Element && event.target.closest('[data-no-activity]')) return;
  if (!store.server?.settings.idle_enabled || !store.online) return;
  const now = Date.now();
  if (now - lastActivity < 15_000) return;
  lastActivity = now;
  run('activity', {}, { quiet: true });
}
