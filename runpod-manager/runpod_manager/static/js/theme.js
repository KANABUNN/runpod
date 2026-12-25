// 画面の配色の選択。選んだ内容は、このPCの管理画面サーバーが覚える（ブラウザーには保存しない）。
// 変えるのは色だけで、入力途中の内容、処理、停止の設定には手を付けない。

import { ApiError, accept, post } from './api.js';
import { toast } from './actions.js';
import { store, update } from './store.js';

export const THEMES = [
  {
    value: 'auto',
    label: '自動（端末に合わせる）',
    short: '自動',
    icon: 'auto',
    note: '端末のライト／ダーク設定に合わせます。端末側で配色を変えると、この画面も切り替わります。',
    scheme: 'light dark',
  },
  {
    value: 'light',
    label: 'ライト',
    short: 'ライト',
    icon: 'light',
    note: '端末の設定にかかわらず、いつも明るい配色にします。',
    scheme: 'light',
  },
  {
    value: 'dark',
    label: 'ダーク',
    short: 'ダーク',
    icon: 'dark',
    note: '端末の設定にかかわらず、いつも暗い配色にします。',
    scheme: 'dark',
  },
];

// まだサーバーに渡せていない選択があれば、それを優先する
const chosen = () => store.ui.theme ?? store.server?.appearance.theme ?? document.documentElement.dataset.theme;

export const currentTheme = () => THEMES.find((theme) => theme.value === chosen());

let sending = false;
let waiting = null; // 送れなかったときの状態。新しい状態が届いたら送り直す

/** 次回の起動へ引き継げないときの説明。引き継げるなら null。 */
export function themeWarning() {
  if (store.ui.theme && (waiting || !store.online)) {
    return '管理画面サーバーに接続できないため、配色はこの画面を開いている間だけ反映します。つながると、もう一度保存します。';
  }
  if (store.server?.appearance.saved === false) {
    return '配色の選択を保存できませんでした。いまの起動中は反映しますが、次回の起動には引き継げません。';
  }
  return null;
}

export function chooseTheme(theme) {
  if (theme === chosen()) return;
  update((s) => {
    s.ui.theme = theme;
  });
  send();
}

// 続けて選び直しても、最後の選択が残るように、1つずつ順に送る
async function send() {
  if (sending) return;
  sending = true;
  try {
    while (store.ui.theme) {
      const theme = store.ui.theme;
      const { state } = await post('appearance', { theme });
      accept(state);
      update((s) => {
        if (s.ui.theme === theme) s.ui.theme = null;
      });
    }
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    waiting = store.server;
  } finally {
    sending = false;
  }
  const warning = themeWarning();
  if (warning) toast('error', warning);
}

/** 選択を画面全体に反映する。描画のたびに呼ぶ。 */
export function applyTheme() {
  if (waiting && store.online && store.server !== waiting) {
    waiting = null;
    send();
  }
  const root = document.documentElement;
  const theme = currentTheme();
  if (root.dataset.theme === theme.value) return;
  root.dataset.theme = theme.value;
  document.querySelector('meta[name="color-scheme"]').content = theme.scheme;
}
