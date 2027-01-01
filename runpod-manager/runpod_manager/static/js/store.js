// 画面側の状態。サーバーから届いた最新の状態と、入力途中の内容だけを持つ。

// 管理画面を起動したときのモード。ページを受け取った時点で決まり、画面から変える方法はない。
// 別のモードで起動し直されたら、ページごと読み込み直す（api.js）
export const MODE = document.documentElement.dataset.mode ?? 'demo';
export const live = MODE === 'gemma';

// 1つの用途の入力。読み書きは forms.js で行う
const emptyForm = () => ({
  values: {}, // 変えた項目だけを、入力欄の内容のまま持つ
  typed: {}, // 「自動」にする前に指定していた数値
  checked: {}, // 誤りのまま入力を終えた項目。直るまで、欄のすぐ下に理由を出す
  tried: false, // 誤りがあって実行できなかったことがあるか
  refused: null, // サーバーに断られた理由
});

export const store = {
  server: null, // /api/state の内容
  meta: null, // /api/meta の内容
  online: true, // 管理画面サーバーと通信できているか
  receivedAt: null, // 最後に受け取った時刻（サーバーと切れたときの表示用）
  logs: { id: -1, entries: [] },
  ui: {
    route: { page: 'home', service: null },
    dialog: null,
    toasts: [],
    pending: new Set(),
    errors: {}, // 設定画面の入力欄の近くに出す誤りの説明
    selected: new Set(),
    logFilter: 'all',
    theme: null, // 選んだばかりで、まだサーバーに渡せていない配色
    settings: null,
    chatPreviews: new Map(), // 送信済みの添付画像。このタブの中だけで表示する
    sending: new Set(), // 会話で送っている途中の添付画像。応答が届くまでの間だけ持つ
    // ここから3つは、実モデル用の会話だけで使う
    session: crypto.randomUUID(), // このタブの番号。送った画像を、ほかのタブから使えないようにする
    sent: new Map(), // 送った質問の画像。このタブの中だけで持ち、表示と「入力欄に戻す」に使う
    attempt: null, // 送っている途中か、受け付けられたかを確かめられていない送信
    leftOut: null, // 枚数の上限に収まらず、会話に添付しなかった画像
    // 用途ごとに、詳細を開いているか
    detail: { chat: false, tts: false, image: false, music: false, score: false },
    imageMode: 'new',
    // 画像だけは、新規生成と編集の入力を分けて持つ
    forms: {
      chat: emptyForm(),
      tts: emptyForm(),
      image_new: emptyForm(),
      image_edit: emptyForm(),
      music: emptyForm(),
      score: emptyForm(),
    },
    tools: { open: false, tab: 'operate', scenario: 'T01', logText: '' },
  },
};

const listeners = new Set();
let scheduled = false;

export function subscribe(listener) {
  listeners.add(listener);
}

// 状態を書き換え、次の描画の機会にまとめて画面へ反映する
export function update(change) {
  change?.(store);
  if (scheduled) return;
  scheduled = true;
  queueMicrotask(() => {
    scheduled = false;
    for (const listener of listeners) listener(store);
  });
}

// 監視と通信の両方がつながっているときだけ、表示中の値を「現在の値」とみなせる
export const isKnown = () => store.online && Boolean(store.server?.known);

export const service = (id) => store.server.services.find((item) => item.id === id);
