// 実モデル用のホーム、ファイル、設定。つながっているのは会話・画像認識だけで、Podは操作しない。
// 取得できない値は「未取得」と書き、見本の値や0で埋めない。

import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { AiBadge, Button, Card, Empty, LinkButton, Meter, Note, PodBadge, Steps } from '../components/ui.js';
import { AppearanceCard } from './settings.js';
import { NowHead, NowPanel, Tile, UnknownFigure } from './home.js';
import { isPending, openDialog, requestStart } from '../actions.js';
import { cancelJob } from '../conversation.js';
import { service, store } from '../store.js';
import { NOT_READ, UNKNOWN, bytes, clock, count, decimal, gib } from '../lib/format.js';

const { dd, div, dl, dt, h1, h2, h3, li, ol, p, section, span, strong, ul } = tags;

export function LiveHomeView() {
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'ホーム'),
    div({ class: 'home-top' }, h(ChatAi), h(PodCost), h(LiveMetrics)),
    div({ class: 'home-bottom' }, h(Work), h(Memory), h(WhenDone)),
  );
}

// --- 会話・画像認識 -----------------------------------------------------

const LOOK = { error: 'error', not_installed: 'off', stopped: 'off' };

function ChatAi() {
  const { online, server } = store;
  const chat = service('chat');
  const others = server.services.filter((item) => item.state === 'not_connected');
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      { icon: 'chat', title: chat.name, tone: online ? LOOK[chat.state] : 'off' },
      div(
        { class: 'now-state' },
        h(AiBadge, { service: chat, known: online, large: true }),
        span({ class: 'model', translate: 'no' }, chat.model),
      ),
    ),
    p({ class: 'now-text' }, chatText(chat)),
    server.operation && online ? h(Steps, { stages: server.operation.stages, paused: false }) : null,
    h(ChatActions, { chat }),
    div(
      { class: 'now-switch' },
      p({ class: 'eyebrow' }, 'ほかのAI（未接続）'),
      p({ class: 'now-text' }, `${others.map((item) => `「${item.name}」`).join('')}は、この画面ではまだ使えません。`),
    ),
  );
}

function chatText(chat) {
  const { online, server } = store;
  if (!online) return `最後の確認（${clock(server.pod.confirmed_at)}）では「${chat.label}」でした。いまも同じとは限りません。`;
  switch (chat.state) {
    case 'starting':
      return 'モデルをGPUに読み込んでいます。GPUで動いていることを確かめるまで、利用可能にはなりません。';
    case 'ending':
      return '推論サーバーを終了し、VRAMが空いたことを確かめています。';
    case 'ready':
    case 'busy':
      return '日本語で質問できます。画像を添えて、内容を聞くこともできます。';
    case 'error':
      return '上の「対処」を確かめて、起動し直すか、停止中に戻してください。';
    default:
      return chat.start_reason ?? '「起動」を押すと、ファイル、空き容量、GPU、ポートを確かめてから、モデルを読み込みます。';
  }
}

// 状態に応じた操作。AI一覧と会話の画面でも、同じ動きにする
function ChatActions({ chat }) {
  const end = (text) =>
    h(
      Button,
      {
        key: 'end',
        icon: 'end',
        disabled: Boolean(chat.end_reason),
        onclick: () => openDialog({ type: 'end', target: 'chat' }),
        'data-act': 'end-ai',
      },
      text,
    );
  const row = (...children) => div({ class: 'button-row' }, children);
  switch (chat.state) {
    case 'ready':
    case 'busy':
      return row(
        h(LinkButton, { key: 'open', variant: 'primary', icon: 'open', href: '#/ai/chat' }, chat.open_label),
        end('AIを終了'),
      );
    case 'starting':
      return row(end('起動をやめる'));
    case 'stopped':
    case 'not_installed':
      return row(
        h(
          Button,
          {
            variant: 'primary',
            icon: 'play',
            disabled: Boolean(chat.start_reason),
            busy: isPending('ai/start'),
            onclick: () => requestStart('chat'),
            'data-act': 'start-chat',
          },
          '起動',
        ),
      );
    default:
      return null;
  }
}

// --- Podの料金 ----------------------------------------------------------

function PodCost() {
  const { meta, online, server } = store;
  return section(
    { class: 'billing billing-unknown', 'aria-labelledby': 'billing-title' },
    div(
      { class: 'billing-head' },
      span({ class: 'billing-lamp' }, span({ class: 'lamp', 'aria-hidden': 'true' }), 'AIとは別にかかります'),
      server.rehearsal ? null : h(PodBadge, { pod: server.pod, online }),
    ),
    h2({ id: 'billing-title' }, 'Podの稼働料金'),
    p({ class: 'billing-amount' }, span({ class: 'billing-word' }, NOT_READ)),
    p({ class: 'billing-text' }, 'この画面では、料金と稼働時間を取得できません。Runpodの画面で確認してください。'),
    div(
      { class: 'billing-stop' },
      strong(null, meta.stop_notice),
      p(null, 'この画面には、Podを止める操作も、時間が経つと自動で止まるしくみもありません。'),
    ),
  );
}

// --- 計測値 -------------------------------------------------------------

function LiveMetrics() {
  const { online, server } = store;
  const { gpu, host } = server.metrics;
  const at = clock(server.metrics.taken_at);
  // 1つの計測値。取得できない値は、その項目だけを「未取得」にする
  const tile = (icon, label, value, format, unit, detail) => {
    if (value === null || value === undefined) return h(Tile, { icon, label, value: NOT_READ });
    if (!online) {
      return h(Tile, { icon, label, value: UNKNOWN, notes: [`最後の値 ${format(value)} ${unit}`, `${at} 時点`] });
    }
    return h(Tile, { icon, label, value: format(value), unit }, detail);
  };
  const meter = (value, max, name, text, warnAt) =>
    typeof value === 'number' && max ? h(Meter, { value, max, name, text, warnAt }) : null;
  const total = gpu?.vram_total_mib ?? null;
  return h(
    Card,
    {
      id: 'metrics-title',
      tone: 'metrics',
      icon: 'chip',
      title: 'GPUとメモリー',
      aside: span({ translate: 'no' }, server.pod.gpu ?? `名前は${NOT_READ}`),
    },
    ul(
      { class: 'tiles' },
      tile('chip', 'GPU使用率', gpu?.utilization_percent, count, '%', meter(gpu?.utilization_percent, 100, 'GPU使用率', `${gpu?.utilization_percent}%`, 1.1)),
      tile('memory', 'VRAM使用量', gpu?.vram_used_mib, gib, total ? `/ ${gib(total)} GiB` : 'GiB', [
        meter(gpu?.vram_used_mib, total, 'VRAM使用量', gpu ? `${gib(gpu.vram_used_mib ?? 0)} / ${gib(total ?? 0)} GiB` : '', 0.95),
        total ? p({ class: 'tile-note' }, `${count(gpu.vram_used_mib ?? 0)} / ${count(total)} MiB`) : null,
      ]),
      tile('heat', 'GPU温度', gpu?.temperature_c, count, '℃'),
      tile('bolt', '消費電力', gpu?.power_w, count, 'W', gpu?.power_limit_w ? p({ class: 'tile-note' }, `上限 ${count(gpu.power_limit_w)} W`) : null),
      tile('memory', 'RAM使用量', host?.ram_used_gb, decimal, 'GB'),
    ),
    gpu ? null : h(Note, null, 'nvidia-smi からGPUの状態を読み取れていません。'),
  );
}

// --- 処理・会話・使い終わったら --------------------------------------------

function Work() {
  const { jobs, queue } = store.server;
  const card = (...children) => h(Card, { id: 'queue-title', icon: 'clock', title: '処理と待ち件数' }, children);
  if (!store.online) {
    return card(
      h(UnknownFigure, { title: '生成中と待ち' }),
      p({ class: 'card-text' }, `最後の確認では、生成中${queue.running}件・待ち${queue.waiting}件でした。`),
    );
  }
  const active = jobs.filter((job) => job.status === 'running' || job.status === 'queued');
  return card(
    dl(
      { class: 'figures' },
      div(null, dt(null, '生成中'), dd(null, strong(null, String(queue.running)), '件')),
      div(null, dt(null, '待ち'), dd(null, strong(null, String(queue.waiting)), '件')),
    ),
    active.length
      ? ul(
          { class: 'job-list' },
          active.map((job) =>
            li(
              { key: job.id },
              span({ class: 'job-title' }, job.stopping ? `${job.title}（中断しています）` : job.title),
              h(
                Button,
                {
                  variant: 'small',
                  disabled: job.stopping || isPending(`cancel:${job.id}`),
                  onclick: () => cancelJob(job.id),
                },
                job.status === 'running' ? '返答を中断' : '取り消す',
              ),
            ),
          ),
        )
      : h(Empty, null, 'いま生成している返答はありません。'),
  );
}

function Memory() {
  const { images, messages } = store.server.workspace;
  const questions = messages.filter((message) => message.role === 'user').length;
  return h(
    Card,
    { id: 'memory-title', icon: 'chat', title: 'いまの会話' },
    store.online
      ? dl(
          { class: 'figures' },
          div(null, dt(null, '質問'), dd(null, strong(null, String(questions)), '件')),
          div(null, dt(null, '画像'), dd(null, strong(null, String(images.count)), '枚')),
        )
      : h(UnknownFigure, { title: '質問と画像' }),
    p(
      { class: 'card-text' },
      `${images.count ? `画像は合計 ${bytes(images.bytes)} です。` : ''}会話と画像は保存しません。「新しい会話」を始めるか、管理画面を止めると消えます。`,
    ),
  );
}

const WhenDone = () =>
  h(
    Card,
    { id: 'done-title', icon: 'power', title: '使い終わったら' },
    ol(
      { class: 'numbered' },
      li(null, '「AIを終了」で、VRAMが空いたことを確かめる'),
      li(null, '管理画面とJupyterLabを止め、PCのSSH転送を終える'),
      li(null, strong(null, 'RunpodでPodを停止し、停止済みになったことを確かめる')),
    ),
    p({ class: 'card-text' }, 'Podを停止するまで、料金はかかり続けます。'),
  );

// --- ファイル -----------------------------------------------------------

export function LiveFilesView() {
  const { online, server } = store;
  const { storage } = server;
  const { temp_free_gb: free, temp_total_gb: total } = storage;
  const readable = free !== null && total !== null;
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'ファイル'),
    ul(
      { class: 'storage' },
      li(
        { class: 'card' },
        h3(null, '一時ディスクの空き'),
        p(
          { class: 'storage-value' },
          strong(null, !online ? UNKNOWN : readable ? `${decimal(free)} GB` : NOT_READ),
          readable ? span(null, `/ ${decimal(total)} GB`) : null,
        ),
        readable && online
          ? h(Meter, { value: total - free, max: total, name: '一時ディスクの使用量', text: `${decimal(total - free)} GB使用中` })
          : null,
        p({ class: 'card-text' }, '推論サーバーの実行用ファイルを置きます。Podを停止すると消えますが、次の起動で作り直します。'),
      ),
      li(
        { class: 'card' },
        h3(null, '永続領域'),
        p({ class: 'storage-value' }, strong(null, NOT_READ)),
        p({ class: 'card-text' }, span({ translate: 'no' }, storage.volume_mount)),
        p({ class: 'card-text' }, 'モデルを置いています。Podを停止しても残ります。使用量はRunpodの画面で確認してください。'),
      ),
    ),
    h(
      Card,
      { id: 'kept-title', icon: 'lock', title: '会話と画像の扱い' },
      p({ class: 'card-text' }, '会話と、質問に添えた画像は、ファイルには保存しません。Podのメモリーの中だけで扱います。'),
      p({ class: 'card-text' }, '残しておきたい返答は、会話の画面で文章を選んでコピーしてください。'),
    ),
  );
}

// --- 設定 ---------------------------------------------------------------

const Fact = ({ name, children }) => div(null, dt(null, name), dd(null, children));

export function LiveSettingsView() {
  const { meta, server } = store;
  return div(
    { class: 'view view-narrow' },
    h1({ tabindex: '-1' }, '設定'),
    h(AppearanceCard),
    h(
      Card,
      { id: 'target-title', icon: 'lock', title: '接続先' },
      dl(
        { class: 'facts' },
        h(
          Fact,
          { name: 'いまの接続先' },
          server.rehearsal
            ? '試験用の推論サーバー（実モデルではありません）'
            : '同じPodの中の推論サーバー（この画面だけが使います）',
        ),
        h(Fact, { name: '起動のしかた' }, '実モデル用として起動しています。画面から、接続先やデモへ切り替えることはできません。'),
        h(Fact, { name: 'この画面を開ける範囲' }, '動かしている環境の中だけ（127.0.0.1）。PCからは、SSH転送を通して開きます。'),
        h(Fact, { name: 'アイドル停止' }, 'ありません。Podは、Runpodの画面で停止します。'),
        div(null, dt(null, '版'), dd({ translate: 'no' }, meta.version)),
      ),
    ),
  );
}
