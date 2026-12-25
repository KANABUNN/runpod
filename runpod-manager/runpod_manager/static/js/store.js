// 画面側の状態。サーバーから届いた最新の状態と、入力途中の内容だけを持つ。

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
    errors: {}, // 入力欄の近くに出す誤りの説明
    selected: new Set(),
    logFilter: 'all',
    settings: null,
    chatPreviews: new Map(), // 送信済みの添付画像。このタブの中だけで表示する
    drafts: {
      chat: { message: '', images: [] },
      tts: { text: '', voice: 'female_calm', style: 'normal' },
      image: { mode: 'new', prompt: '', size: 'landscape', instruction: '', source: null },
      music: { description: '', lyrics: '' },
      score: { source: null },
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
