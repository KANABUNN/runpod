// 実モデル用の会話の操作：画像の転送、送信、確かめ直し、中断、入力欄に戻す。
//
// 画像は「送信」を押すまで、選んだファイルへの参照のまま、このタブの中に持つ。押すと1枚ずつPodへ
// 転送し、質問には受付番号だけを添える。返事が届かないときは、受け付けられたかが分からないので、
// 同じ依頼番号で確かめ直す。同じ番号なら、サーバーは二重に生成しない。

import { ApiError, accept, post, refresh, upload } from './api.js';
import { closeDialog, isPending, run, toast } from './actions.js';
import { clearSent, goToField, paramsOf, readForm, setValue } from './forms.js';
import { followAgain } from './follow.js';
import { store, update } from './store.js';

export const SENDING = 'jobs/submit:chat';
// トークン数を数え終えるまで待つ。画像が多いと、数えるのにも時間がかかる
const SUBMIT = { timeout: 90_000 };
const RETRY_AFTER = 1000;

const UNSURE =
  '送信が受け付けられたかを、確かめられませんでした。入力は残っています。' +
  'もう一度「送信」を押すと、同じ依頼として確かめます。二重に生成することはありません。';
const NOT_SENT =
  '画像をPodに転送できませんでした。質問は送っていません。入力は残っています。' +
  'SSH転送がつながっているかを確かめて、もう一度送ってください。';

// 返事が届いていない。サーバーが断ったのとは違い、届いていた可能性がある
const isUnsure = (error) => error.code === 'OFFLINE' || error.code === 'ERROR';

// 返事が届かないときは、少し待ってから1度だけ、自動で送り直す
async function persist(task) {
  try {
    return await task();
  } catch (error) {
    if (!(error instanceof ApiError) || !isUnsure(error)) throw error;
  }
  await new Promise((resolve) => setTimeout(resolve, RETRY_AFTER));
  return task();
}

const sameImages = (a, b) => a.length === b.length && a.every((image, index) => image === b[index]);

// 確かめられなかった送信と同じ内容なら、その番号をもう一度使う
function attemptFor(params, images) {
  const { server, ui } = store;
  const { instance, workspace } = server;
  const content = JSON.stringify([instance, workspace.conversation, { ...params, images: null }]);
  const before = ui.attempt;
  if (before?.content === content && sameImages(before.images, images)) return before;
  return { id: crypto.randomUUID(), instance, conversation: workspace.conversation, content, images, asked: false };
}

const show = (attempt, changes) => update(() => Object.assign(attempt, changes));

/** いまの入力を送る。受け付けられるまで、入力欄の文章と画像は消さない。 */
export async function sendChat() {
  if (isPending(SENDING)) return;
  const read = readForm('chat');
  if (read.errors.length) {
    update((s) => {
      s.ui.forms.chat.tried = true;
    });
    goToField('chat', read.errors[0].spec.key);
    return;
  }
  const params = paramsOf(read);
  const attempt = attemptFor(params, read.values.images);
  update((s) => {
    Object.assign(s.ui.forms.chat, { tried: false, refused: null });
    s.ui.pending.add(SENDING);
    s.ui.attempt = attempt;
  });
  try {
    const images = await transfer(attempt);
    show(attempt, { asked: true, step: '文脈枠に収まるかを確かめています', stop: null });
    const question = {
      instance: attempt.instance,
      conversation: attempt.conversation,
      session: store.ui.session,
      request_id: attempt.id,
      service: 'chat',
      params: { ...params, images },
    };
    const result = await persist(() => post('jobs/submit', question, SUBMIT));
    followAgain();
    accept(result.state);
    update((s) => {
      s.ui.sent.set(result.data.job, attempt.images);
      s.ui.attempt = null;
    });
    clearSent('chat', read);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    await explain(error, attempt);
  } finally {
    update((s) => s.ui.pending.delete(SENDING));
  }
}

async function transfer(attempt) {
  const { id: request, images, instance } = attempt;
  const stop = new AbortController();
  const refs = [];
  for (const [position, { file }] of images.entries()) {
    show(attempt, { step: `画像をPodに転送しています（${position + 1}/${images.length}）`, stop });
    const about = { instance, session: store.ui.session, request, position };
    const { id } = await persist(() => upload(file, about, stop.signal));
    refs.push(id);
  }
  return refs;
}

// 受け付けられなかった理由を出す。入力はそのまま残す
async function explain(error, attempt) {
  const unsure = isUnsure(error);
  const message = unsure ? (attempt.asked ? UNSURE : NOT_SENT) : error.message;
  const stopped = error.code === 'STOPPED';
  update((s) => {
    if (!unsure) s.ui.attempt = null;
    if (!stopped) s.ui.forms.chat.refused = { key: error.field, message };
  });
  if (!unsure) discard(attempt);
  if (stopped) toast('info', '送信をやめました。入力は残っています。');
  // 起動し直されていたら、次の更新で上の理由が消える。理由は、更新しても残るお知らせにも出す
  if (error.code === 'RESET') toast('error', message);
  if (error.field) goToField('chat', error.field);
  await refresh();
}

// 送るのをやめた画像を、期限を待たずにPodの側からも消す。届かなくても、時間が経てば消える
function discard({ id, images, instance }) {
  if (!images.length) return;
  post('chat/attachments/discard', { instance, session: store.ui.session, request_id: id }).catch((error) => {
    if (!(error instanceof ApiError)) throw error;
  });
}

/** 画像を転送している間だけ、送信をやめられる。 */
export const stopSending = () => store.ui.attempt?.stop?.abort();

/** 待っている質問を取り消す。返答の途中なら中断する。 */
export const cancelJob = (job) => run('jobs/cancel', { job }, { key: `cancel:${job}` });

export async function startNewConversation(conversation) {
  if (await run('chat/new', { conversation })) closeDialog();
}

/** 書きかけの入力があるか。あるときは、前の質問で上書きしない。 */
export function hasDraft() {
  const { message, images } = readForm('chat').items;
  return Boolean(message.raw.trim()) || images.raw.length > 0;
}

/** 失敗、中断、取り消しになった質問を、入力欄に戻す。画像は、このタブで選んだものだけを戻せる。 */
export function restore({ job, text, attachments }) {
  if (hasDraft()) return;
  const images = store.ui.sent.get(job) ?? [];
  setValue('chat', 'message', text);
  setValue('chat', 'images', images);
  if (images.length < attachments.length) {
    toast('info', '文章だけを戻しました。画面を開き直したため、画像は選び直してください。');
  }
  goToField('chat', 'message');
}
