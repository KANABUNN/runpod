import { h, tags } from '../lib/vdom.js';
import { Badge, Empty, RawText } from '../components/ui.js';
import { Choices } from '../components/inputs.js';
import { store, update } from '../store.js';
import { dateTime } from '../lib/format.js';

const { code, div, h1, h2, li, ol, p, span, strong } = tags;

const LOOK = {
  started: ['progress', 'play'],
  success: ['ready', 'check'],
  failed: ['error', 'alert'],
  cancelled: ['off', 'close'],
  held: ['warn', 'pause'],
  info: ['off', 'info'],
};

const FILTERS = [
  { value: 'all', label: 'すべて' },
  { value: 'problem', label: '失敗と保留' },
  { value: 'pod', label: 'Podと監視' },
];

const MATCH = {
  all: () => true,
  problem: (entry) => entry.result === 'failed' || entry.result === 'held',
  pod: (entry) => entry.target === 'Pod' || entry.target === '監視',
};

export function LogsView() {
  const { ui, logs, server } = store;
  const entries = logs.entries.filter(MATCH[ui.logFilter]);
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'ログ・復旧'),
    h(Lead, { online: store.online, failures: server.failures }),
    div(
      { class: 'card' },
      div(
        { class: 'log-head' },
        h2(null, '操作と障害の記録'),
        h(Choices, {
          name: 'log-filter',
          title: '表示する記録',
          options: FILTERS,
          value: ui.logFilter,
          onchange: (value) =>
            update((s) => {
              s.ui.logFilter = value;
            }),
        }),
      ),
      p({ class: 'card-text' }, '新しい順です。秘密情報らしい文字列は、記録する前に伏せています。入力した文章は記録しません。'),
      entries.length
        ? ol({ class: 'logs' }, entries.map((entry) => h(LogRow, { key: entry.id, entry })))
        : h(Empty, null, ui.logFilter === 'all' ? 'まだ記録はありません。' : '条件に合う記録はありません。'),
    ),
  );
}

function Lead({ online, failures }) {
  if (!online) return p({ class: 'lead' }, 'いまの障害の有無は確認できません。最後に受け取った記録を表示しています。');
  if (failures.length) return p({ class: 'lead' }, '対処が必要なものが上に出ています。ボタンを押すと復旧の手順を始めます。');
  return p({ class: 'lead lead-ok' }, h(Badge, { tone: 'ready', icon: 'check' }, '対処が必要な障害はありません'));
}

function LogRow({ key, entry }) {
  const [tone, icon] = LOOK[entry.result];
  return li(
    { key, class: `log log-${entry.result}` },
    span({ class: 'log-time' }, dateTime(entry.at)),
    div(
      { class: 'log-what' },
      strong(null, entry.target),
      span(null, entry.operation),
      h(Badge, { tone, icon }, entry.result_label),
    ),
    div(
      { class: 'log-detail' },
      p(null, entry.message),
      entry.remedy ? p({ class: 'log-remedy' }, span({ class: 'term' }, '対処'), span(null, entry.remedy)) : null,
      entry.code ? p({ class: 'log-code' }, span({ class: 'term' }, 'コード'), code({ translate: 'no' }, entry.code)) : null,
      entry.masked && !entry.raw ? p({ class: 'raw-note' }, `秘密情報らしい文字列を${entry.masked}か所伏せています。`) : null,
      h(RawText, { raw: entry.raw, masked: entry.masked }),
    ),
  );
}
