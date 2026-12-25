// 画面の操作。送る前の確認と、結果の知らせ方をここにまとめる。

import { ApiError, accept, download, post, refresh } from './api.js';
import { goToField, paramsOf, readForm, serviceOf } from './forms.js';
import { openPreview } from './previews.js';
import { service, store, update } from './store.js';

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
    if (!quiet) report(error.message);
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

export async function confirmEnd(id) {
  if (await run('ai/end', { service: id })) closeDialog();
}

export const cancelReservation = () => run('reservation/cancel');

export function recover(action) {
  if (action === 'reconnect') return run('monitor/reconnect');
  if (action === 'recheck') return run('pod/recheck');
  return run('ai/recover', { action });
}

export async function confirmPodStop(acknowledged) {
  if (await run('pod/stop', { acknowledged })) closeDialog();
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

// 選んだファイルは、名前とサイズだけを使う。中身はこのタブの中のプレビューにしか使わない
export function pickFile(file) {
  return file ? { ...describe(file), url: openPreview(file) } : null;
}

export async function registerFiles(files) {
  for (const file of files) await run('files/register', describe(file), { key: `register:${file.name}` });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// 転送 → 受け取り → 完了の通知、の順に進める。
// 途中で失敗したり画面を閉じたりした場合、ファイルは「未保存」のまま残る
export async function saveFiles(ids) {
  const key = `save:${ids.join(',')}`;
  if (!ids.length || isPending(key)) return;
  const started = await run('files/export', { files: ids }, { key });
  if (!started) return;
  update((s) => s.ui.pending.add(key));
  try {
    const { transfer } = started.data;
    const { instance } = started.state;
    for (;;) {
      const now = store.server.transfers.find((t) => t.id === transfer);
      if (store.server.instance !== instance) return;
      if (!now && store.server.known) {
        report('ファイルの受け取りを確認できませんでした。もう一度保存してください。');
        return;
      }
      if (now?.ready && store.server.known) break;
      await sleep(150);
    }
    const names = store.server.files.filter((f) => ids.includes(f.id)).map((f) => f.name);
    const blob = await download(`files/export?id=${encodeURIComponent(transfer)}&download`);
    saveBlob(blob, names.length === 1 ? names[0] : bundleName());
    await run('files/saved', { transfer }, { key: `saved:${transfer}` });
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    report(`${error.message}ファイルは未保存のままです。`);
  } finally {
    update((s) => s.ui.pending.delete(key));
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

// 文字入力やクリックがあったことを、間隔を空けて知らせる。試験ツールの操作は数えない
export function noteActivity(event) {
  if (event.target instanceof Element && event.target.closest('[data-no-activity]')) return;
  if (!store.server?.settings.idle_enabled || !store.online) return;
  const now = Date.now();
  if (now - lastActivity < 15_000) return;
  lastActivity = now;
  run('activity', {}, { quiet: true });
}
