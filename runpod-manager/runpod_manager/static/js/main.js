import { h, render, tags } from './lib/vdom.js';
import { Icon } from './components/icons.js';
import { Banners, Navigation, StatusBar, Strip, Toasts } from './components/shell.js';
import { DialogHost } from './components/dialogs.js';
import { HomeView } from './views/home.js';
import { AiListView } from './views/ai-list.js';
import { ServiceView } from './views/service.js';
import { FilesView } from './views/files.js';
import { LogsView } from './views/logs.js';
import { SettingsView } from './views/settings.js';
import { LiveFilesView, LiveHomeView, LiveSettingsView } from './views/live.js';
import { ToolsPanel } from './panels/tools.js';
import { closeDialog, noteActivity, toast } from './actions.js';
import { applyTheme } from './theme.js';
import { followMessages } from './follow.js';
import { releasePreviews } from './previews.js';
import { startPolling } from './api.js';
import { live, service, store, subscribe, update } from './store.js';
import { countdown } from './lib/format.js';

const { button, div, header, main, p, strong } = tags;

const VIEWS = {
  home: ['ホーム', live ? LiveHomeView : HomeView],
  ai: ['AI一覧', AiListView],
  files: ['ファイル', live ? LiveFilesView : FilesView],
  logs: ['ログ・復旧', LogsView],
  settings: ['設定', live ? LiveSettingsView : SettingsView],
};

// --- 画面の切り替え ---------------------------------------------------

function readRoute() {
  const [page, id] = location.hash.replace(/^#\/?/, '').split('/');
  if (page === 'ai' && id && id in store.ui.detail) return { page: 'service', service: id };
  return { page: page in VIEWS ? page : 'home', service: null };
}

function onRouteChange() {
  update((s) => {
    s.ui.route = readRoute();
  });
  closeDialog();
  // 描画が終わってから、新しい画面の見出しへ読み上げ位置を移す
  setTimeout(() => {
    window.scrollTo(0, 0);
    document.querySelector('#main h1')?.focus({ preventScroll: true });
  });
}

// --- 全体 -------------------------------------------------------------

function Loading() {
  return div(
    { class: 'app' },
    header({ class: `strip${live ? ' strip-live' : ''}` }, strong(null, live ? '実モデル用' : 'デモ・実機未接続')),
    div(
      { class: 'loading', role: 'status' },
      h(Icon, { spin: true, size: 32 }),
      p(null, store.online ? '読み込んでいます…' : '管理画面サーバーに接続できません。起動しているか確認してください。'),
    ),
  );
}

function App() {
  const { server, meta, ui } = store;
  if (!server || !meta) return h(Loading);
  const { route } = ui;
  const view = route.page === 'service' ? h(ServiceView, { id: route.service }) : h(VIEWS[route.page][1]);
  return div(
    { class: `app${ui.tools.open ? ' app-with-tools' : ''}` },
    button(
      { type: 'button', class: 'skip', onclick: () => document.getElementById('main').focus() },
      '本文へ移動',
    ),
    h(Strip),
    div(
      { class: 'layout' },
      h(Navigation),
      div(
        { class: 'column' },
        h(StatusBar),
        main(
          { id: 'main', class: 'content', tabindex: '-1' },
          h(Banners),
          div({ key: `${route.page}-${route.service}` }, view),
        ),
      ),
      ui.tools.open ? h(ToolsPanel) : null,
    ),
    h(Toasts),
    h(DialogHost),
  );
}

function pageTitle() {
  const { server, online, ui } = store;
  const { route } = ui;
  const name = route.page === 'service' && server ? service(route.service).name : VIEWS[route.page]?.[0] ?? '';
  const idle = server?.idle;
  const notice = online && idle?.phase === 'notice' ? `【停止まで ${countdown(idle.seconds_to_stop)}】` : '';
  const mark = live ? (server?.rehearsal ? '（模擬試験）' : '') : '（デモ）';
  return `${notice}${name}｜Runpod 統合管理画面${mark}`;
}

// --- 出来事のお知らせ -------------------------------------------------

const TONE = { success: 'success', failed: 'error' };
let announced = { instance: null, id: 0 };

// サーバー側で起きた完了や失敗を、短いお知らせで伝える
function announce({ server }) {
  if (!server) return;
  if (announced.instance !== server.instance) {
    announced = { instance: server.instance, id: server.log_id };
    return;
  }
  const explained = new Set(server.failures.map((failure) => failure.code));
  const fresh = server.events.filter((event) => event.id > announced.id).reverse();
  announced.id = Math.max(announced.id, server.log_id);
  for (const event of fresh) {
    // 原因と対処を画面に出している障害は、重ねて知らせない
    if (event.code && explained.has(event.code)) continue;
    toast(TONE[event.result] ?? 'info', event.message);
  }
}

// --- 開始 -------------------------------------------------------------

const root = document.getElementById('app');

subscribe((state) => {
  applyTheme();
  render(h(App), root);
  releasePreviews();
  followMessages();
  document.title = pageTitle();
  announce(state);
});

window.addEventListener('hashchange', onRouteChange);
for (const name of ['keydown', 'pointerdown']) {
  document.addEventListener(name, noteActivity, { passive: true });
}

update((s) => {
  s.ui.route = readRoute();
});
startPolling();
