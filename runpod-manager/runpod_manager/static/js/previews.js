// 選んだ画像と音声を、この画面の中だけで見せるためのURL。作ることと解放することを、ここにまとめる。
//
// 解放し忘れると、使い終えたファイルへの参照が、タブを閉じるまで残る。早く解放しすぎると、
// 送った会話や書きかけの入力で見られなくなる。外す、選び直す、送る、会話が消えるなど、
// 使い終わる場面は多く、同じ画像を下書きと会話の両方で使うこともあるので、操作ごとには解放しない。
// 画面を描いたあとに、もうどこからも使っていないものをまとめて解放する。

import { isKnown, store } from './store.js';

const made = new Set();

export function openPreview(file) {
  const url = URL.createObjectURL(file);
  made.add(url);
  return url;
}

// 全用途の下書き、会話に残した画像、送っている途中の画像
function inUse({ forms, chatPreviews, sending, sent, attempt }) {
  const drafts = Object.values(forms).flatMap((form) => Object.values(form.values).flat());
  const images = [...drafts, ...[...sent.values()].flat(), ...(attempt?.images ?? [])];
  return new Set([...images.map((value) => value?.url), ...[...chatPreviews.values(), ...sending].flat()]);
}

/** 使い終えたプレビューを解放する。描画のたびに呼ぶ。 */
export function releasePreviews() {
  const { server, ui } = store;
  // 状態を確認できない間は、会話から消えたとは決めつけない
  if (isKnown()) {
    const jobs = new Set(server.workspace.messages.map((message) => message.job));
    for (const kept of [ui.chatPreviews, ui.sent]) {
      for (const job of kept.keys()) if (!jobs.has(job)) kept.delete(job);
    }
  }
  const used = inUse(ui);
  for (const url of made) {
    if (used.has(url)) continue;
    URL.revokeObjectURL(url);
    made.delete(url);
  }
}
