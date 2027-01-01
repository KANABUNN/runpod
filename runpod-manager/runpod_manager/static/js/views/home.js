import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import {
  AiBadge,
  Button,
  Card,
  Empty,
  LinkButton,
  Meter,
  Note,
  PodBadge,
  Progress,
  Steps,
} from '../components/ui.js';
import { billingLook } from '../components/shell.js';
import { isPending, openDialog, recover, requestStart, run } from '../actions.js';
import { isKnown, service, store } from '../store.js';
import { UNKNOWN, clock, count, countdown, decimal, duration, gib } from '../lib/format.js';

const { button, dd, div, dl, dt, h1, h2, li, p, section, span, strong, ul } = tags;

const CONTINUES = 'Podは稼働中です。利用料金は続きます。';

export function HomeView() {
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'ホーム'),
    div({ class: 'home-top' }, h(CurrentAi), h(BillingPanel), h(Metrics)),
    div({ class: 'home-bottom' }, h(Queue), h(Unsaved), h(IdleStop)),
  );
}

// --- いまのAI ---------------------------------------------------------

function CurrentAi() {
  const { server } = store;
  if (!isKnown()) return h(CurrentUnknown);
  if (server.operation) return h(CurrentOperation);
  if (server.pod.state === 'stopped') return h(CurrentStopped);
  if (server.current && service(server.current).state !== 'error') return h(CurrentRunning);
  return h(CurrentNone);
}

export const NowPanel = ({ children }) =>
  section({ class: 'card now', 'aria-labelledby': 'now-title' }, children);

export const NowHead = ({ icon, title, tone, children }) =>
  div(
    { class: 'now-head' },
    div({ class: `now-icon${tone ? ` now-icon-${tone}` : ''}` }, h(Icon, { name: icon, size: 30 })),
    div(null, p({ class: 'eyebrow' }, 'いまのAI'), h2({ id: 'now-title' }, title), children),
  );

function CurrentNone() {
  const { server } = store;
  const failed = server.failures.some((failure) => failure.scope === 'ai');
  const text = failed
    ? '上の「対処」を行うか、別のAIを選んでください。'
    : server.pod.blocked_reason ?? '使うAIを選ぶと、必要なモデルだけを読み込みます。';
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      failed
        ? { icon: 'alert', tone: 'error', title: '利用できるAIはありません' }
        : { icon: 'apps', tone: 'off', title: '起動中のAIはありません' },
      p({ class: 'now-text' }, text),
    ),
    h(ChoiceGrid, { services: server.services }),
    server.pod.state === 'running' ? h(Note, { icon: 'meter', tone: 'cost' }, CONTINUES) : null,
  );
}

function ChoiceGrid({ services }) {
  return ul(
    { class: 'choices' },
    services.map((item) =>
      li(
        { key: item.id },
        button(
          {
            type: 'button',
            class: 'choice',
            disabled: Boolean(item.start_reason) || isPending('ai/start'),
            title: item.start_reason,
            onclick: () => requestStart(item.id),
            'data-act': `start-${item.id}`,
          },
          h(Icon, { name: item.id, size: 26 }),
          span({ class: 'choice-name' }, item.name),
          span(
            { class: 'choice-note' },
            item.state === 'not_installed' ? '未導入' : item.state === 'error' ? 'エラー・再試行' : '起動する',
          ),
        ),
      ),
    ),
  );
}

function CurrentOperation() {
  const { operation } = store.server;
  const icon = operation.target ?? operation.source ?? 'power';
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      { icon: operation.kind === 'pod_stop' ? 'power' : icon, title: operation.title },
      p(
        { class: 'now-text' },
        operation.target
          ? `準備ができると「${service(operation.target).open_label}」を使えます。`
          : operation.kind === 'pod_stop'
            ? '停止を確認するまで、料金の加算は続きます。'
            : CONTINUES,
      ),
    ),
    h(Steps, { stages: operation.stages, paused: operation.paused }),
  );
}

function CurrentRunning() {
  const { server } = store;
  const current = service(server.current);
  const others = server.services.filter((item) => item.id !== current.id);
  const running = server.jobs.find((job) => job.status === 'running');
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      { icon: current.id, title: current.name },
      div(
        { class: 'now-state' },
        h(AiBadge, { service: current, known: true, large: true }),
        span({ class: 'model', translate: 'no' }, current.model),
      ),
    ),
    running
      ? div(
          { class: 'now-job' },
          span(null, running.title),
          h(Progress, { value: running.progress, name: '処理の進み具合' }),
        )
      : null,
    div(
      { class: 'now-main' },
      h(
        LinkButton,
        { variant: 'primary', icon: 'open', href: `#/ai/${current.id}`, block: true },
        current.open_label,
      ),
    ),
    div(
      { class: 'now-switch' },
      p({ class: 'eyebrow' }, 'ほかのAIに切り替える'),
      ul(
        { class: 'chips' },
        others.map((item) =>
          li(
            { key: item.id },
            button(
              {
                type: 'button',
                class: 'chip',
                disabled: Boolean(item.start_reason),
                title: item.start_reason,
                onclick: () => requestStart(item.id),
                'data-act': `start-${item.id}`,
              },
              h(Icon, { name: item.id, size: 18 }),
              span(null, item.name),
            ),
          ),
        ),
      ),
    ),
    div(
      { class: 'now-end' },
      h(
        Button,
        {
          icon: 'end',
          disabled: Boolean(current.end_reason),
          onclick: () => openDialog({ type: 'end', target: current.id }),
          'data-act': 'end-ai',
        },
        'AIを終了',
      ),
      p(null, current.end_reason ?? '終了しても、Podは稼働したままです。利用料金は続きます。'),
    ),
  );
}

function CurrentStopped() {
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      { icon: 'power', tone: 'off', title: 'Podは停止済みです' },
      p({ class: 'now-text' }, 'AIは使えません。Podの起動は、Runpodコンソールで行います。'),
    ),
    h(Note, null, 'デモでは「デモを初期化」で、Podが稼働している最初の状態に戻せます。'),
    div(
      { class: 'button-row' },
      h(Button, { icon: 'refresh', onclick: () => openDialog({ type: 'reset' }) }, 'デモを初期化'),
    ),
  );
}

function CurrentUnknown() {
  const { server, online } = store;
  const last = server.current ? service(server.current) : null;
  return h(
    NowPanel,
    null,
    h(
      NowHead,
      { icon: 'question', tone: 'off', title: 'AIの状態は不明です' },
      p(
        { class: 'now-text' },
        last
          ? `最後の確認（${clock(server.pod.confirmed_at)}）では「${last.name}」が${last.label}でした。いまも同じとは限りません。`
          : `最後の確認（${clock(server.pod.confirmed_at)}）では、起動中のAIはありませんでした。`,
      ),
    ),
    online && server.failures.some((failure) => failure.scope === 'monitor')
      ? div(
          { class: 'button-row' },
          h(
            Button,
            {
              variant: 'primary',
              icon: 'refresh',
              busy: isPending('monitor/reconnect'),
              onclick: () => recover('reconnect'),
            },
            '再接続',
          ),
        )
      : null,
  );
}

// --- 料金とPod --------------------------------------------------------

const BILLING_TEXT = {
  on: 'Podが稼働している間、AIを終了しても加算されます。',
  off: 'Podが停止したため、稼働料金は増えません。',
  unknown: '状態を確認できないため、稼働が続いているものとして推定しています。',
};

function BillingPanel() {
  const { server, online } = store;
  const { billing, demo, pod } = server;
  const look = billingLook();
  const stopping = pod.state === 'stopping' || server.operation?.kind === 'pod_stop';
  return section(
    { class: `billing billing-${look.state}`, 'aria-labelledby': 'billing-title' },
    div(
      { class: 'billing-head' },
      span({ class: 'billing-lamp' }, span({ class: 'lamp', 'aria-hidden': 'true' }), look.text),
      h(PodBadge, { pod, online }),
    ),
    h2({ id: 'billing-title' }, '今回の推定稼働料金'),
    p({ class: 'billing-amount' }, span({ class: 'digits' }, billing.display), span({ class: 'unit' }, '米ドル')),
    p({ class: 'billing-text' }, BILLING_TEXT[look.state]),
    dl(
      { class: 'billing-list' },
      div(null, dt(null, '稼働時間'), dd(null, duration(billing.seconds), demo.auto_clock || look.state === 'off' ? null : span({ class: 'tag' }, '計測は手動'))),
      div(null, dt(null, '参考単価'), dd(null, `${billing.rate}米ドル／時`)),
    ),
    p(
      { class: 'billing-note' },
      '稼働秒数 × 参考単価 ÷ 3,600 の推定です。Global Volumeの保管料とリクエスト料は含みません。実際の請求額とは異なることがあります。',
    ),
    div(
      { class: 'billing-stop' },
      div(null, strong(null, 'Podを停止'), p(null, '料金の加算を止めます。一時領域のファイルは消えます。')),
      h(
        Button,
        {
          variant: 'stop',
          icon: 'power',
          busy: stopping,
          disabled: Boolean(pod.blocked_reason),
          onclick: () => openDialog({ type: 'stop' }),
          'data-act': 'stop-pod',
        },
        stopping ? '停止処理中' : 'Podの停止を試す',
      ),
      pod.blocked_reason && !stopping ? p({ class: 'billing-reason' }, pod.blocked_reason) : null,
    ),
  );
}

// --- 計測値 -----------------------------------------------------------

export function Tile({ icon, label, value, unit, notes = [], children }) {
  return li(
    { class: 'tile', key: label },
    p({ class: 'tile-label' }, h(Icon, { name: icon, size: 18 }), span(null, label)),
    p({ class: 'tile-value' }, strong(null, value), unit ? span(null, unit) : null),
    notes.map((note) => p({ key: note, class: 'tile-note' }, note)),
    children,
  );
}

function Metrics() {
  const { metrics, pod } = store.server;
  const { gpu, host } = metrics;
  const known = isKnown();
  const at = clock(metrics.taken_at);
  // 取得できない値は「不明」とする。最後の値があれば、時刻を添えて別に示す
  const tile = (reading, icon, label, value, unit, lastText, detail) => {
    if (known && metrics.stopped) return h(Tile, { icon, label, value: '—', notes: ['Pod停止のため計測なし'] });
    if (!reading) return h(Tile, { icon, label, value: UNKNOWN, notes: ['計測値を取得できません'] });
    if (!known) return h(Tile, { icon, label, value: UNKNOWN, notes: [`最後の値 ${lastText}`, `${at} 時点`] });
    return h(Tile, { icon, label, value, unit }, detail);
  };

  const vram = gpu ? gib(gpu.vram_used_mib) : null;
  const vramTotal = gpu ? gib(gpu.vram_total_mib) : null;
  return h(
    Card,
    {
      id: 'metrics-title',
      tone: 'metrics',
      icon: 'chip',
      title: 'GPUとメモリー',
      aside: [span({ class: 'tag' }, 'デモ値'), span({ translate: 'no' }, pod.gpu)],
    },
    ul(
      { class: 'tiles' },
      tile(
        gpu,
        'chip',
        'GPU使用率',
        gpu && count(gpu.utilization_percent),
        '%',
        gpu && `${count(gpu.utilization_percent)}%`,
        gpu && h(Meter, { value: gpu.utilization_percent, max: 100, name: 'GPU使用率', text: `${count(gpu.utilization_percent)}%`, warnAt: 1.1 }),
      ),
      tile(
        gpu,
        'memory',
        'VRAM使用量',
        vram,
        `/ ${vramTotal} GiB`,
        `${vram} GiB`,
        gpu && [
          h(Meter, { value: gpu.vram_used_mib, max: gpu.vram_total_mib, name: 'VRAM使用量', text: `${vram} / ${vramTotal} GiB`, warnAt: 0.95 }),
          p({ class: 'tile-note' }, `${count(gpu.vram_used_mib)} / ${count(gpu.vram_total_mib)} MiB`),
        ],
      ),
      tile(
        gpu,
        'heat',
        'GPU温度',
        gpu && count(gpu.temperature_c),
        '℃',
        gpu && `${count(gpu.temperature_c)}℃`,
        p({ class: 'tile-note' }, gpu && gpu.temperature_c >= 83 ? '高めです' : '通常の範囲'),
      ),
      tile(
        gpu,
        'bolt',
        '消費電力',
        gpu && count(gpu.power_w),
        'W',
        gpu && `${count(gpu.power_w)} W`,
        gpu && [
          h(Meter, { value: gpu.power_w, max: gpu.power_limit_w, name: '消費電力', text: `${count(gpu.power_w)} W`, warnAt: 1.1 }),
          p({ class: 'tile-note' }, `上限 ${count(gpu.power_limit_w)} W`),
        ],
      ),
      tile(
        host,
        'memory',
        'RAM使用量',
        host && decimal(host.ram_used_gb),
        host && `/ ${count(host.ram_total_gb)} GB`,
        host && `${decimal(host.ram_used_gb)} GB`,
        host && h(Meter, { value: host.ram_used_gb, max: host.ram_total_gb, name: 'RAM使用量', text: `${decimal(host.ram_used_gb)} / ${count(host.ram_total_gb)} GB` }),
      ),
    ),
  );
}

// --- 処理・成果物・アイドル停止 ----------------------------------------

export const UnknownFigure = ({ title }) =>
  dl({ class: 'figures' }, div(null, dt(null, title), dd(null, strong({ class: 'figure-word' }, UNKNOWN))));

function Queue() {
  const { jobs, queue } = store.server;
  if (!isKnown()) {
    return h(
      Card,
      { id: 'queue-title', icon: 'clock', title: '処理と待ち件数' },
      h(UnknownFigure, { title: '処理中と待ち' }),
      p({ class: 'card-text' }, `最後の確認では、処理中${queue.running}件・待ち${queue.waiting}件でした。`),
    );
  }
  const active = jobs.filter((job) => job.status === 'running' || job.status === 'queued');
  const reason = store.server.pod.blocked_reason;
  return h(
    Card,
    { id: 'queue-title', icon: 'clock', title: '処理と待ち件数' },
    dl(
      { class: 'figures' },
      div(null, dt(null, '処理中'), dd(null, strong(null, String(queue.running)), '件')),
      div(null, dt(null, '待ち'), dd(null, strong(null, String(queue.waiting)), '件')),
    ),
    active.length
      ? ul(
          { class: 'job-list' },
          active.map((job) =>
            li(
              { key: job.id },
              span({ class: 'job-title' }, job.title),
              job.status === 'running'
                ? h(Progress, { value: job.progress, name: job.title })
                : h(
                    Button,
                    {
                      variant: 'small',
                      disabled: Boolean(reason) || isPending(`cancel:${job.id}`),
                      onclick: () => run('jobs/cancel', { job: job.id }, { key: `cancel:${job.id}` }),
                    },
                    '待ちを取り消す',
                  ),
            ),
          ),
        )
      : h(Empty, null, 'いま動いている処理はありません。'),
  );
}

function Unsaved() {
  const { files, unsaved, pod } = store.server;
  const unconfirmed = files.filter((file) => file.evacuation === 'unconfirmed').length;
  const title = '手元に保存していないもの';
  if (!isKnown()) {
    return h(
      Card,
      { id: 'unsaved-title', icon: 'save', title: '未保存の成果物' },
      h(UnknownFigure, { title }),
      p({ class: 'card-text' }, `最後の確認では、${unsaved.length}件でした。`),
    );
  }
  return h(
    Card,
    { id: 'unsaved-title', icon: 'save', title: '未保存の成果物' },
    dl({ class: 'figures' }, div(null, dt(null, title), dd(null, strong(null, String(unsaved.length)), '件'))),
    unsaved.length
      ? p({ class: 'card-text' }, 'Podを停止すると消えます。必要なものは手元に保存してください。')
      : h(Empty, null, pod.state === 'stopped' ? '一時領域は、Podの停止で消去されました。' : '未保存のものはありません。'),
    unconfirmed
      ? p({ class: 'card-text' }, `うち${unconfirmed}件は「保存未確認」です。保存先で中身を確かめてください。`)
      : null,
    div({ class: 'button-row' }, h(LinkButton, { icon: 'folder', href: '#/files' }, 'ファイルを開く')),
  );
}

function idleText() {
  const { idle, settings } = store.server;
  if (!store.online) return [UNKNOWN, '管理画面サーバーに接続できないため、確認できません。'];
  switch (idle.phase) {
    case 'disabled':
      return ['無効', '操作がなくても自動では停止しません。'];
    case 'inactive':
      return ['対象外', 'Podが稼働中のときだけ判定します。'];
    case 'counting':
      return [
        idle.extended ? '延長中' : '計測中',
        `操作がないまま ${countdown(idle.seconds_to_notice)} 過ぎると予告し、その${settings.notice_minutes}分後に停止します。`,
      ];
    case 'notice':
      return ['予告中', `停止まで ${countdown(idle.seconds_to_stop)}`];
    default:
      return ['保留中', idle.overdue ? '期限を過ぎましたが、停止していません。' : '次の理由がある間は停止しません。'];
  }
}

function IdleStop() {
  const { idle } = store.server;
  const [title, text] = idleText();
  return h(
    Card,
    { id: 'idle-card-title', icon: 'power', title: 'アイドル停止' },
    dl({ class: 'figures' }, div(null, dt(null, '自動停止'), dd(null, strong({ class: 'figure-word' }, title)))),
    p({ class: 'card-text' }, text),
    idle.phase === 'held' && store.online
      ? ul({ class: 'hold-list' }, idle.holds.map((hold) => li({ key: hold.code }, h(Icon, { name: 'pause', size: 16 }), hold.label)))
      : null,
    div({ class: 'button-row' }, h(LinkButton, { icon: 'sliders', href: '#/settings' }, '設定を開く')),
  );
}
