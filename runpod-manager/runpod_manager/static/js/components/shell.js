import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { AiBadge, Badge, Button, FailureCard, PodBadge } from './ui.js';
import {
  cancelReservation,
  dismissToast,
  isPending,
  openDialog,
  recover,
  run,
} from '../actions.js';
import { isKnown, live, service, store, update } from '../store.js';
import { currentTheme } from '../theme.js';
import { ThemeChoices } from './theme-choices.js';
import { NOT_READ, clock, countdown } from '../lib/format.js';

const { a, div, header, li, nav, p, section, span, strong, ul } = tags;

const PAGES = [
  { page: 'home', href: '#/', label: 'ホーム', icon: 'home' },
  { page: 'ai', href: '#/ai', label: 'AI一覧', icon: 'apps' },
  { page: 'files', href: '#/files', label: 'ファイル', icon: 'folder' },
  { page: 'logs', href: '#/logs', label: 'ログ・復旧', icon: 'log' },
  { page: 'settings', href: '#/settings', label: '設定', icon: 'sliders' },
];

export const toggleTools = () =>
  update((s) => {
    s.ui.tools.open = !s.ui.tools.open;
  });

// 全画面の一番上に固定し、どの画面でも、デモなのか実モデル用なのかが分かるようにする
export const Strip = () => h(live ? LiveStrip : DemoStrip);

// 試験用の推論サーバーにつないでいるときは、返答が本物ではないことを先に伝える
function LiveStrip() {
  const { rehearsal } = store.server;
  return header(
    { class: `strip${rehearsal ? '' : ' strip-live'}` },
    strong(null, rehearsal ? '実モデル用・模擬試験' : '実モデル用'),
    span(
      { class: 'strip-text' },
      rehearsal
        ? '試験用の推論サーバーにつないでいます。返答は決まった文で、AIは動いていません。'
        : store.meta.stop_notice,
    ),
    div({ class: 'strip-actions' }, h(ThemeMenu)),
  );
}

function DemoStrip() {
  const { open } = store.ui.tools;
  return header(
    { class: 'strip' },
    strong(null, 'デモ・実機未接続'),
    span({ class: 'strip-text' }, '表示はすべて架空のデータです。Runpodには接続せず、課金も発生しません。'),
    div(
      { class: 'strip-actions', 'data-no-activity': '' },
      h(ThemeMenu),
      h(
        Button,
        {
          variant: 'strip',
          icon: 'flask',
          onclick: toggleTools,
          'aria-expanded': String(open),
          'aria-controls': 'tools',
          'data-act': 'tools',
        },
        '試験ツール',
        open ? span({ class: 'strip-more' }, 'を閉じる') : null,
      ),
    ),
  );
}

// どの画面からでも配色を変えられるようにする。開閉はブラウザーの標準の機能に任せる
function ThemeMenu() {
  const theme = currentTheme();
  return [
    h(
      Button,
      { variant: 'strip', icon: theme.icon, popovertarget: 'theme-menu', 'data-act': 'theme' },
      span({ class: 'strip-more' }, `配色：${theme.short}`),
    ),
    div(
      { id: 'theme-menu', class: 'theme-menu', popover: 'auto', role: 'dialog', 'aria-labelledby': 'theme-menu-title' },
      strong({ id: 'theme-menu-title' }, '画面の配色'),
      h(ThemeChoices, { name: 'theme-menu', onpick: closeMenu }),
    ),
  ];
}

const closeMenu = () => document.getElementById('theme-menu').hidePopover();

export function Navigation() {
  const { page } = store.ui.route;
  const problems = store.server?.failures.length ?? 0;
  const files = store.server?.files ?? [];
  const unsaved = store.server?.unsaved.length ?? 0;
  const unconfirmed = files.some((file) => file.evacuation === 'unconfirmed');
  return nav(
    { class: 'nav', 'aria-label': '画面の切り替え' },
    div(
      { class: 'brand' },
      h(Icon, { name: 'chip', size: 26 }),
      span(null, 'Runpod', h('br'), '統合管理画面'),
    ),
    ul(
      null,
      PAGES.map((item) => {
        const current = page === item.page || (page === 'service' && item.page === 'ai');
        const count = { logs: problems, files: unsaved }[item.page] ?? 0;
        const note = { logs: '対処が必要', files: unconfirmed ? '未保存・保存未確認' : '未保存' }[item.page];
        return li(
          { key: item.page },
          a(
            { href: item.href, 'aria-current': current ? 'page' : null },
            h(Icon, { name: item.icon, size: 22 }),
            span({ class: 'nav-label' }, item.label),
            count
              ? span(
                  { class: `nav-count nav-count-${item.page}`, title: `${note} ${count}件` },
                  span({ class: 'visually-hidden' }, note),
                  String(count),
                )
              : null,
          ),
        );
      }),
    ),
  );
}

// どの画面でも、Pod・AI・料金の状態が分かる帯
export function StatusBar() {
  const { server, online } = store;
  const known = isKnown();
  const current = server.current ? service(server.current) : null;
  const { operation } = server;
  const moving = operation?.target ? service(operation.target) : null;
  const shown = moving ?? current;
  return div(
    { class: 'status', role: 'group', 'aria-label': '現在の状態' },
    div(
      { class: 'status-item status-pod' },
      span({ class: 'status-term' }, 'Pod'),
      server.rehearsal
        ? h(Badge, { tone: 'off', icon: 'flask' }, '模擬試験')
        : h(PodBadge, { pod: server.pod, online }),
    ),
    div(
      { class: 'status-item status-ai' },
      span({ class: 'status-term' }, 'AI'),
      shown
        ? [
            span({ class: 'status-name' }, shown.name),
            operation && known
              ? h(Badge, { tone: 'progress' }, `${operation.number}/${operation.stages.length}`)
              : h(AiBadge, { service: shown, known }),
          ]
        : known
          ? span({ class: 'status-name' }, server.pod.state === 'stopped' ? 'なし' : '起動していません')
          : h(Badge, { tone: 'unknown', icon: 'question' }, '不明'),
    ),
    h(live ? LiveMeter : MiniMeter),
    div(
      { class: 'status-item status-time' },
      span({ class: 'status-term' }, '最終更新'),
      span({ class: known ? '' : 'stale' }, clock(server.pod.confirmed_at)),
    ),
  );
}

// 料金の見せ方。確認できないときは、止まったとは書かない
export function billingLook() {
  const { server, online } = store;
  const { active } = server.billing;
  if (!online || active === null) return { state: 'unknown', text: '課金 継続の可能性' };
  return active ? { state: 'on', text: '課金 継続中' } : { state: 'off', text: '加算 停止' };
}

function MiniMeter() {
  const look = billingLook();
  return a(
    { class: `mini-meter mini-meter-${look.state}`, href: '#/' },
    span({ class: 'lamp', 'aria-hidden': 'true' }),
    span({ class: 'mini-meter-state' }, look.text),
    strong(null, store.server.billing.display),
    span({ class: 'mini-meter-unit' }, '米ドル'),
  );
}

// 実モデル用の画面では、料金を取得できない。金額は作らず、AIを終了しても続くことだけを伝える
const LiveMeter = () =>
  a(
    { class: 'mini-meter mini-meter-unknown', href: '#/', title: store.meta.stop_notice },
    span({ class: 'lamp', 'aria-hidden': 'true' }),
    span({ class: 'mini-meter-state' }, 'Podの料金'),
    strong(null, NOT_READ),
  );

// --- お知らせ帯 -------------------------------------------------------

const CHECK_SERVER = live
  ? 'PCのSSH転送が切れていないか、Podの中で管理画面が動いているかを確認してください。'
  : '管理画面を起動したウィンドウを確認してください。';

function OfflineBanner() {
  if (store.online) return null;
  return section(
    { class: 'banner banner-error', role: 'alert' },
    h(Icon, { name: 'alert', size: 24 }),
    div(
      { class: 'banner-text' },
      strong(null, '管理画面サーバーに接続できません'),
      p(
        null,
        `表示は ${clock(store.receivedAt)} に受け取った内容です。Podの停止や課金の終了を意味するものではありません。`,
        CHECK_SERVER,
        'つながると自動で更新します。',
      ),
    ),
  );
}

function IdleBanner() {
  const { idle, settings } = store.server;
  // 切れている間は残り時間が分からないので、予告は出さない。実モデル用には、自動停止がない
  if (idle?.phase !== 'notice' || !store.online) return null;
  return section(
    { class: 'banner banner-warn', 'aria-labelledby': 'idle-title' },
    h(Icon, { name: 'clock', size: 24 }),
    div(
      { class: 'banner-text' },
      strong({ id: 'idle-title' }, '操作がないため、まもなくPodを停止します'),
      p(null, '停止まで ', span({ class: 'countdown' }, countdown(idle.seconds_to_stop)), '。続けて使う場合は選んでください。'),
    ),
    div(
      { class: 'button-row' },
      h(
        Button,
        {
          variant: 'primary',
          icon: 'clock',
          busy: isPending('idle/extend'),
          onclick: () => run('idle/extend'),
          'data-act': 'idle-extend',
        },
        `${settings.extend_minutes}分延長する`,
      ),
      h(
        Button,
        {
          icon: 'close',
          busy: isPending('idle/cancel'),
          onclick: () => run('idle/cancel'),
          'data-act': 'idle-cancel',
        },
        '停止を取り消す',
      ),
      h(Button, { icon: 'power', onclick: () => openDialog({ type: 'stop' }) }, 'いま停止する'),
    ),
  );
}

function ReservationBanner() {
  const { reservation } = store.server;
  if (!reservation) return null;
  return section(
    { class: 'banner banner-info', 'aria-label': '切替の予約' },
    h(Icon, { name: 'swap', size: 24 }),
    div(
      { class: 'banner-text' },
      strong(null, `「${service(reservation.target).name}」への切替を予約中`),
      p(null, `「${service(reservation.source).name}」の処理がすべて終わったら切り替えます。処理は中断しません。`),
    ),
    div(
      { class: 'button-row' },
      h(
        Button,
        {
          icon: 'close',
          busy: isPending('reservation/cancel'),
          disabled: !store.online,
          onclick: cancelReservation,
          'data-act': 'cancel-reservation',
        },
        '予約を取り消す',
      ),
    ),
  );
}

// 詳しい説明を出す画面以外では、1行にまとめて「ログ・復旧」へ案内する
function FailureBanner({ failure }) {
  const [primary] = failure.actions;
  return section(
    { class: 'banner banner-error', role: 'alert' },
    h(Icon, { name: 'alert', size: 24 }),
    div({ class: 'banner-text' }, strong(null, failure.title), p(null, failure.effect)),
    div(
      { class: 'button-row' },
      h(
        Button,
        { variant: 'primary', icon: 'refresh', disabled: !store.online, onclick: () => recover(primary.id) },
        primary.label,
      ),
      a({ class: 'button button-plain', href: '#/logs' }, span(null, '原因と対処を見る')),
    ),
  );
}

const DETAIL_PAGES = new Set(['home', 'ai', 'logs']);

export function Banners() {
  const { server, ui } = store;
  const detailed = DETAIL_PAGES.has(ui.route.page);
  return div(
    { class: 'banners' },
    h(OfflineBanner),
    h(IdleBanner),
    server.failures.map((failure) =>
      div(
        { key: `${failure.scope}-${failure.at}` },
        detailed ? h(FailureCard, { failure }) : h(FailureBanner, { failure }),
      ),
    ),
    h(ReservationBanner),
  );
}

export function Toasts() {
  return div(
    { class: 'toasts', role: 'status', 'aria-live': 'polite' },
    store.ui.toasts.map((toast) =>
      div(
        { key: toast.id, class: `toast toast-${toast.tone}` },
        h(Icon, { name: { success: 'check', error: 'alert', info: 'info' }[toast.tone], size: 20 }),
        span(null, toast.message),
        h(
          'button',
          { type: 'button', class: 'toast-close', 'aria-label': 'お知らせを閉じる', onclick: () => dismissToast(toast.id) },
          h(Icon, { name: 'close', size: 18 }),
        ),
      ),
    ),
  );
}
