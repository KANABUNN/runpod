import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { Button, Switch } from '../components/ui.js';
import { toggleTools } from '../components/shell.js';
import { isPending, run, toast } from '../actions.js';
import { store, update } from '../store.js';
import { countdown, duration } from '../lib/format.js';
import { GUIDE } from './guide.js';

const { aside, button, div, fieldset, h2, h3, label, li, ol, p, section, span, strong, textarea, ul } = tags;

// 実在しない値。形だけを秘密情報に似せている
const SAMPLE_SECRETS = [
  'Authorization: Bearer demo-abc123def456',
  'HF_TOKEN=hf_demo1234567890',
  'RUNPOD_API_KEY=rpa_DEMO1234567890',
  'パスワード：himitsu-no-aikotoba',
  'max_tokens=4096 （伏せない例）',
].join('\n');

const TABS = [
  { id: 'operate', label: '操作' },
  { id: 'states', label: '状態' },
  { id: 'guide', label: '試験手順' },
];

const set = (change) => update((s) => Object.assign(s.ui.tools, change));

// 試験ツールの操作は、アイドル停止の判定で利用者の操作に数えない
export function ToolsPanel() {
  const { tab } = store.ui.tools;
  return aside(
    { class: 'tools', id: 'tools', 'aria-labelledby': 'tools-title', 'data-no-activity': '' },
    div(
      { class: 'tools-head' },
      h2({ id: 'tools-title' }, h(Icon, { name: 'flask' }), '試験ツール'),
      button(
        { type: 'button', class: 'icon-button', 'aria-label': '試験ツールを閉じる', onclick: toggleTools },
        h(Icon, { name: 'close' }),
      ),
    ),
    p({ class: 'tools-lead' }, '試作版だけの機能です。時計を進めたり、障害や状態を再現したりできます。'),
    div(
      { class: 'tabs', role: 'tablist', 'aria-label': '試験ツールの種類' },
      TABS.map((item) =>
        button(
          {
            key: item.id,
            type: 'button',
            role: 'tab',
            id: `tab-${item.id}`,
            'aria-selected': String(tab === item.id),
            'aria-controls': 'tool-body',
            tabindex: tab === item.id ? '0' : '-1',
            onclick: () => set({ tab: item.id }),
            onkeydown: moveTab,
          },
          item.label,
        ),
      ),
    ),
    div(
      { key: tab, class: 'tool-body', id: 'tool-body', role: 'tabpanel', 'aria-labelledby': `tab-${tab}` },
      // サーバーと切れている間は、中のボタンをまとめて無効にする。手順は読めるままにする
      fieldset(
        { class: 'tool-fields', disabled: !store.online && tab !== 'guide' },
        h({ operate: Operate, states: States, guide: Guide }[tab]),
      ),
    ),
  );
}

function moveTab(event) {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  const index = TABS.findIndex((item) => item.id === store.ui.tools.tab);
  const next = TABS[(index + step + TABS.length) % TABS.length].id;
  set({ tab: next });
  queueMicrotask(() => document.getElementById(`tab-${next}`)?.focus());
}

const Group = ({ title, children }) => section({ class: 'tool-group' }, h3(null, title), children);

// --- 操作 -------------------------------------------------------------

const MINUTES = [1, 5, 10, 30];

function Operate() {
  const { server, meta, ui } = store;
  const { demo, idle, billing } = server;
  return div(
    null,
    h(
      Group,
      { title: '時計' },
      p({ class: 'tool-reading' }, '稼働時間 ', strong(null, duration(billing.seconds)), `　${billing.display}米ドル`),
      h(
        Switch,
        {
          checked: demo.auto_clock,
          onchange: (event) => run('demo/clock', { auto: event.target.checked }),
          'data-act': 'auto-clock',
        },
        '料金とアイドルの計測を自動で進める',
      ),
      p(
        { class: 'tool-note' },
        'オフにすると、下のボタンを押したときだけ進みます。AIの起動などの動きは止まりません。進めた分だけ、最終更新やログの時刻も先になります。',
      ),
      div(
        { class: 'tool-row' },
        MINUTES.map((minutes) =>
          h(
            Button,
            {
              key: minutes,
              variant: 'small',
              disabled: isPending('demo/advance'),
              onclick: () => run('demo/advance', { seconds: minutes * 60 }),
              'data-act': `advance-${minutes}`,
            },
            `＋${minutes}分`,
          ),
        ),
      ),
      h(
        Button,
        {
          variant: 'small',
          block: true,
          disabled: !['counting', 'held'].includes(idle.phase) || (idle.phase === 'held' && idle.overdue),
          onclick: () => run('demo/advance-idle', { to: 'notice' }),
          'data-act': 'advance-notice',
        },
        'アイドルの期限まで進める',
      ),
      h(
        Button,
        {
          variant: 'small',
          block: true,
          disabled: idle.phase !== 'notice',
          onclick: () => run('demo/advance-idle', { to: 'stop' }),
          'data-act': 'advance-stop',
        },
        idle.phase === 'notice'
          ? `予告の終わりまで進める（残り ${countdown(idle.seconds_to_stop)}）`
          : '予告の終わりまで進める',
      ),
      p({ class: 'tool-note' }, idleNote(idle)),
    ),
    h(
      Group,
      { title: '次の1回だけ失敗させる' },
      meta.faults.map((fault) =>
        div(
          { key: fault.id },
          h(
            Switch,
            {
              checked: demo.armed.includes(fault.id),
              onchange: (event) => run('demo/fault', { fault: fault.id, armed: event.target.checked }),
              'data-act': `fault-${fault.id}`,
            },
            fault.label,
          ),
        ),
      ),
    ),
    h(
      Group,
      { title: '監視' },
      h(
        Button,
        {
          variant: 'small',
          block: true,
          disabled: !demo.connected,
          onclick: () => run('demo/disconnect'),
          'data-act': 'disconnect',
        },
        demo.connected ? '監視を切断する' : '切断中（画面の「再接続」で戻ります）',
      ),
    ),
    h(
      Group,
      { title: '長引く処理' },
      h(
        Switch,
        {
          checked: demo.hold_jobs,
          onchange: (event) => run('demo/hold', { target: 'jobs', held: event.target.checked }),
          'data-act': 'hold-jobs',
        },
        '処理を完了させない',
      ),
      h(
        Switch,
        {
          checked: demo.hold_transfers,
          onchange: (event) => run('demo/hold', { target: 'transfers', held: event.target.checked }),
          'data-act': 'hold-transfers',
        },
        'ファイルの転送を完了させない',
      ),
      p({ class: 'tool-note' }, '残り1割のところで待ち続けます。オフにすると続きから完了します。'),
    ),
    h(
      Group,
      { title: '伏せ字の試験' },
      label({ class: 'visually-hidden', for: 'log-text' }, 'ログに書き込む文字列'),
      textarea({
        id: 'log-text',
        rows: 5,
        maxlength: 4000,
        value: ui.tools.logText || SAMPLE_SECRETS,
        spellcheck: 'false',
        oninput: (event) => set({ logText: event.target.value }),
      }),
      h(
        Button,
        {
          variant: 'small',
          block: true,
          busy: isPending('demo/log'),
          onclick: async () => {
            const result = await run('demo/log', { text: ui.tools.logText || SAMPLE_SECRETS });
            if (result) toast('info', `${result.message}。「ログ・復旧」で確認できます。`);
          },
          'data-act': 'write-log',
        },
        'ログに書き込む',
      ),
      p({ class: 'tool-note' }, '見本は実在しない値です。本物のパスワードやキーは入力しないでください。'),
    ),
    h(
      Group,
      { title: '導入状態と無料枠' },
      server.services.map((item) =>
        div(
          { key: item.id },
          h(
            Switch,
            {
              checked: item.state !== 'not_installed',
              disabled: !server.known || !['stopped', 'not_installed'].includes(item.state),
              onchange: (event) => run('demo/installed', { service: item.id, installed: event.target.checked }),
            },
            `「${item.name}」を導入済みにする`,
          ),
        ),
      ),
      h(
        Switch,
        {
          checked: demo.account_usage_known,
          onchange: (event) => run('demo/account-usage', { known: event.target.checked }),
          'data-act': 'account-usage',
        },
        'アカウント全体の使用量が分かる場合を表示',
      ),
    ),
  );
}

function idleNote(idle) {
  if (idle.phase === 'disabled') return 'アイドル停止は無効です。「設定」で有効にすると使えます。';
  if (idle.phase === 'inactive') return 'Podが稼働中ではないため、アイドルの判定は止まっています。';
  if (idle.phase === 'held' && idle.overdue) return '期限を過ぎ、停止を保留しています。';
  if (idle.phase === 'notice') return '停止の予告中です。';
  return `最後の操作から ${countdown(idle.idle_seconds)}`;
}

// --- 状態 -------------------------------------------------------------

function States() {
  return div(
    null,
    p({ class: 'tool-note' }, '選ぶと、デモを初期化してからその状態を作ります。いまの料金や成果物は消えます。'),
    ul(
      { class: 'preset-list' },
      store.meta.presets.map((preset) =>
        li(
          { key: preset.id },
          button(
            {
              type: 'button',
              class: 'preset',
              disabled: isPending('demo/prepare'),
              onclick: () => prepare('demo/prepare', { preset: preset.id }),
              'data-act': `preset-${preset.id}`,
            },
            h(Icon, { name: 'next', size: 18 }),
            span(null, preset.label),
          ),
        ),
      ),
    ),
  );
}

async function prepare(command, payload) {
  const result = await run(command, payload);
  if (result) toast('info', result.message);
}

// --- 試験手順 ---------------------------------------------------------

function Guide() {
  const selected = GUIDE.find((item) => item.id === store.ui.tools.scenario);
  return div(
    null,
    div(
      { class: 'guide-tabs', role: 'group', 'aria-label': '試験の番号' },
      GUIDE.map((item) =>
        button(
          {
            key: item.id,
            type: 'button',
            'aria-pressed': String(item.id === selected.id),
            onclick: () => set({ scenario: item.id }),
          },
          item.id,
        ),
      ),
    ),
    div(
      { key: selected.id, class: 'guide' },
      h3(null, `${selected.id}　${selected.title}`),
      h(
        Button,
        {
          variant: 'small',
          block: true,
          icon: 'refresh',
          busy: isPending('demo/scenario'),
          disabled: !store.online,
          onclick: () => prepare('demo/scenario', { scenario: selected.id }),
          'data-act': 'prepare-scenario',
        },
        'この試験の準備をする',
      ),
      p({ class: 'tool-note' }, `準備：${selected.ready}`),
      ol({ class: 'guide-steps' }, selected.steps.map((step, index) => li({ key: index }, step))),
      p({ class: 'guide-expect' }, strong(null, '期待する結果'), span(null, selected.expect)),
    ),
  );
}
