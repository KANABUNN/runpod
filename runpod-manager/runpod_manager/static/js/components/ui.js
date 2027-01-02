import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { recover, isPending } from '../actions.js';
import { live, store } from '../store.js';
import { clock } from '../lib/format.js';

const { a, button, code, details, div, h2, h3, label, li, ol, p, pre, section, span, summary } = tags;

// --- 状態の見せ方 -----------------------------------------------------

const AI_LOOK = {
  not_connected: ['off', 'skip'],
  not_installed: ['off', 'skip'],
  stopped: ['off', 'end'],
  starting: ['progress', null],
  ready: ['ready', 'check'],
  busy: ['busy', null],
  ending: ['progress', null],
  error: ['error', 'alert'],
};

const POD_LOOK = {
  running: ['ready', 'play'],
  stopping: ['progress', null],
  stopped: ['off', 'power'],
  unknown: ['unknown', 'question'],
};

export function Badge({ tone, icon, large, children }) {
  return span(
    { class: `badge badge-${tone}${large ? ' badge-large' : ''}` },
    h(Icon, icon ? { name: icon, size: large ? 20 : 16 } : { spin: true, size: large ? 20 : 16 }),
    span(null, children),
  );
}

// 状態を取得できないときは、最後の状態ではなく「不明」と表示する
export function AiBadge({ service, known, large }) {
  if (!known) return h(Badge, { tone: 'unknown', icon: 'question', large }, '不明');
  const [tone, icon] = AI_LOOK[service.state];
  return h(Badge, { tone, icon, large }, service.label);
}

export function PodBadge({ pod, online, large }) {
  const [tone, icon] = POD_LOOK[online ? pod.state : 'unknown'];
  return h(Badge, { tone, icon, large }, online ? pod.label : '状態不明');
}

// 確認画面の見出しに付ける印。実モデル用では、試験用の推論サーバーのときだけ付ける
export const ModeTag = () => {
  const text = live ? (store.server.rehearsal ? '模擬試験' : null) : 'デモ';
  return text ? span({ class: 'demo-tag' }, text) : null;
};
export const DemoResultTag = () => span({ class: 'demo-tag' }, 'デモ結果');

// --- 操作 -------------------------------------------------------------

export function Button({ variant = 'plain', icon, busy, block, children, disabled, ...props }) {
  return button(
    {
      type: 'button',
      ...props,
      class: `button button-${variant}${block ? ' button-block' : ''}`,
      disabled: Boolean(disabled || busy),
      'aria-busy': busy ? 'true' : null,
    },
    busy ? h(Icon, { spin: true }) : icon ? h(Icon, { name: icon }) : null,
    span(null, children),
  );
}

export function LinkButton({ variant = 'plain', icon, href, block, children }) {
  return a(
    { class: `button button-${variant}${block ? ' button-block' : ''}`, href },
    icon ? h(Icon, { name: icon }) : null,
    span(null, children),
  );
}

// --- 囲みと見出し -----------------------------------------------------

export function Card({ title, icon, aside, children, tone, id }) {
  return section(
    { class: `card${tone ? ` card-${tone}` : ''}`, 'aria-labelledby': id },
    title
      ? div(
          { class: 'card-head' },
          h2({ id }, icon ? h(Icon, { name: icon }) : null, span(null, title)),
          aside ? div({ class: 'card-aside' }, aside) : null,
        )
      : null,
    children,
  );
}

export const Note = ({ children, icon = 'info', tone = 'plain' }) =>
  p({ class: `note note-${tone}` }, h(Icon, { name: icon, size: 18 }), span(null, children));

export const Empty = ({ children }) => p({ class: 'empty' }, children);

// --- 計器 -------------------------------------------------------------

// 使用量と上限の比。塗りの色は、余裕がなくなると注意色に変わる
export function Meter({ value, max, name, text, warnAt = 0.9 }) {
  const ratio = Math.min(1, Math.max(0, value / max));
  return div(
    {
      class: `meter${ratio >= warnAt ? ' meter-warn' : ''}`,
      role: 'meter',
      'aria-label': name,
      'aria-valuemin': '0',
      'aria-valuemax': String(max),
      'aria-valuenow': String(value),
      'aria-valuetext': text,
    },
    div({ class: 'meter-fill', style: { width: `${(ratio * 100).toFixed(1)}%` } }),
  );
}

export function Progress({ value, name }) {
  const percent = Math.round(value * 100);
  return div(
    {
      class: 'progress',
      role: 'progressbar',
      'aria-label': name,
      'aria-valuemin': '0',
      'aria-valuemax': '100',
      'aria-valuenow': String(percent),
    },
    div({ class: 'progress-fill', style: { width: `${percent}%` } }),
  );
}

// --- 手順 -------------------------------------------------------------

const STAGE_LOOK = {
  done: ['check', '完了'],
  active: [null, '進行中'],
  failed: ['alert', '失敗'],
  pending: [null, 'これから'],
};

function StepMark({ status, icon, number, waiting }) {
  if (status === 'pending') return span({ 'aria-hidden': 'true' }, String(number));
  if (waiting) return h(Icon, { name: 'question', size: 18 });
  return h(Icon, icon ? { name: icon, size: 18 } : { spin: true, size: 18 });
}

export function Steps({ stages, paused }) {
  return ol(
    { class: 'steps' },
    stages.map((stage, index) => {
      const [icon, text] = STAGE_LOOK[stage.status];
      const waiting = stage.status === 'active' && paused;
      return li(
        {
          key: index,
          class: `step step-${stage.status}`,
          'aria-current': stage.status === 'active' ? 'step' : null,
        },
        span({ class: 'step-mark' }, h(StepMark, { status: stage.status, icon, number: index + 1, waiting })),
        span({ class: 'step-label' }, stage.label),
        span({ class: 'step-state' }, waiting ? '確認待ち' : text),
      );
    }),
  );
}

// --- 障害 -------------------------------------------------------------

export function RawText({ raw, masked }) {
  if (!raw) return null;
  return details(
    { class: 'raw' },
    summary(null, '原文を表示'),
    p(
      { class: 'raw-note' },
      masked
        ? `秘密情報らしい文字列を${masked}か所伏せています。それ以外は記録されたままの表記です。`
        : '記録されたままの表記です。',
    ),
    pre({ translate: 'no', tabindex: '0' }, raw),
  );
}

export function FailureCard({ failure }) {
  const busy = ['ai/recover', 'monitor/reconnect', 'pod/recheck'].some(isPending);
  return section(
    { class: 'failure', role: 'alert' },
    div(
      { class: 'failure-head' },
      h(Icon, { name: 'alert', size: 26 }),
      div(
        null,
        h3(null, failure.title),
        p(
          { class: 'failure-meta' },
          failure.stage
            ? `失敗した段階：${failure.stage.number}/${failure.stage.total} ${failure.stage.label}　`
            : null,
          `${clock(failure.at)}　`,
          code({ translate: 'no' }, failure.code),
        ),
      ),
    ),
    div(
      { class: 'failure-body' },
      p(null, span({ class: 'term' }, '原因'), span(null, failure.cause)),
      p(null, span({ class: 'term' }, 'いまの状態'), span(null, failure.effect)),
      div(
        { class: 'failure-remedy' },
        span({ class: 'term' }, '対処'),
        ol(null, failure.remedies.map((text, index) => li({ key: index }, text))),
      ),
    ),
    div(
      { class: 'button-row' },
      failure.actions.map((action) =>
        h(
          Button,
          {
            key: action.id,
            variant: action.primary ? 'primary' : 'plain',
            icon: action.primary ? 'refresh' : null,
            busy: action.primary && busy,
            disabled: busy || !store.online,
            onclick: () => recover(action.id),
            'data-act': `recover-${action.id}`,
          },
          action.label,
        ),
      ),
    ),
    h(RawText, { raw: failure.raw, masked: failure.raw_masked }),
  );
}

// --- 入力欄 -----------------------------------------------------------

export function Field({ id, title, hint, error, counter, children }) {
  return div(
    { class: `field${error ? ' field-error' : ''}` },
    div(
      { class: 'field-head' },
      label({ for: id }, title),
      counter ? span({ class: 'field-counter' }, counter) : null,
    ),
    children,
    hint ? p({ class: 'field-hint', id: `${id}-hint` }, hint) : null,
    error
      ? p({ class: 'field-message', role: 'alert' }, h(Icon, { name: 'alert', size: 16 }), span(null, error))
      : null,
  );
}

export function Switch({ checked, disabled, onchange, children, ...props }) {
  return label(
    { class: 'switch' },
    h('input', { type: 'checkbox', role: 'switch', checked, disabled, onchange, ...props }),
    span({ class: 'switch-track' }, span({ class: 'switch-knob' })),
    span({ class: 'switch-text' }, children),
  );
}
