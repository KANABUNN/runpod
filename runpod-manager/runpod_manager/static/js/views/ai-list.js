import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { AiBadge, Button, LinkButton, Note, Progress } from '../components/ui.js';
import { isPending, openDialog, recover, requestStart } from '../actions.js';
import { isKnown, live, store } from '../store.js';
import { decimal } from '../lib/format.js';

const { code, div, h1, h2, li, p, span, ul } = tags;

export function AiListView() {
  const { server } = store;
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'AI一覧'),
    p({ class: 'lead' }, LEAD),
    ul({ class: 'ai-list' }, server.services.map((item) => li({ key: item.id }, h(AiRow, { item })))),
    server.pod.state === 'running' && isKnown() ? h(Note, { icon: 'meter', tone: 'cost' }, costText()) : null,
  );
}

const LEAD = live
  ? '使えるのは「会話・画像認識」だけです。ほかの4つは、この画面ではまだ接続していないため、実行できません。'
  : 'GPUは1台のため、同時に使えるAIは1つです。別のAIを選ぶと、いまのAIを終了してから切り替えます。';

const costText = () =>
  live ? store.meta.stop_notice : 'AIを終了しても、Podは稼働したままです。利用料金は続きます。';

function AiRow({ item }) {
  const known = isKnown();
  const running = store.server.jobs.find((job) => job.service === item.id && job.status === 'running');
  const current = store.server.current === item.id && known;
  return div(
    { class: `ai-row${current ? ' ai-row-current' : ''}` },
    div({ class: 'ai-icon' }, h(Icon, { name: item.id, size: 28 })),
    div(
      { class: 'ai-main' },
      h2(null, item.name),
      p(null, item.summary),
      p(
        { class: 'ai-model' },
        span({ class: 'model', translate: 'no' }, item.model),
        code({ translate: 'no' }, item.model_id),
        span(null, `保存サイズ ${decimal(item.storage_gb)} GB（概算）`),
      ),
    ),
    div(
      { class: 'ai-state' },
      h(AiBadge, { service: item, known, large: true }),
      known ? null : p({ class: 'ai-note' }, `最後の確認では「${item.label}」`),
      known && item.note ? p({ class: 'ai-note' }, item.note) : null,
      // 実モデルの返答は長さが決まっていないので、進み具合を割合では示さない
      known && running && !live ? h(Progress, { value: running.progress, name: running.title }) : null,
    ),
    div({ class: 'ai-actions' }, h(AiActions, { item })),
  );
}

// 状態に応じて、起動・開く・終了・再試行を切り替える
function AiActions({ item }) {
  const start = {
    disabled: Boolean(item.start_reason) || isPending('ai/start'),
    onclick: () => requestStart(item.id),
    'data-act': `start-${item.id}`,
  };
  const reason = (text) => (text ? p({ class: 'ai-reason' }, text) : null);

  switch (item.state) {
    case 'not_connected':
      return reason(item.start_reason);
    case 'ready':
    case 'busy':
      return [
        h(LinkButton, { key: 'open', variant: 'primary', icon: 'open', href: `#/ai/${item.id}` }, item.open_label),
        h(
          Button,
          {
            key: 'end',
            icon: 'end',
            disabled: Boolean(item.end_reason),
            onclick: () => openDialog({ type: 'end', target: item.id }),
            'data-act': 'end-ai',
          },
          'AIを終了',
        ),
        reason(item.end_reason),
      ];
    case 'error': {
      const failure = store.server.failures.find((f) => f.scope === 'ai');
      const [primary] = failure?.actions ?? [];
      return [
        h(
          Button,
          {
            key: 'retry',
            variant: 'primary',
            icon: 'refresh',
            disabled: Boolean(store.server.pod.blocked_reason),
            busy: isPending('ai/recover'),
            onclick: () => recover(primary.id),
          },
          '再試行',
        ),
        reason(primary ? `${primary.label}（原因と対処は上の案内を確認）` : null),
      ];
    }
    case 'starting':
      // 読み込みが長いので、実モデル用では途中でやめられる
      if (live) {
        return h(
          Button,
          {
            key: 'end',
            icon: 'end',
            disabled: Boolean(item.end_reason),
            onclick: () => openDialog({ type: 'end', target: item.id }),
            'data-act': 'end-ai',
          },
          '起動をやめる',
        );
      }
      return h(Button, { key: 'moving', busy: true }, '起動しています');
    case 'ending':
      return h(Button, { key: 'moving', busy: true }, '終了しています');
    default:
      return [
        h(
          Button,
          { key: 'start', variant: 'primary', icon: item.start_mode === 'start' || item.start_mode === 'recover' ? 'play' : 'swap', ...start },
          item.start_mode === 'start' || item.start_mode === 'recover' ? '起動' : '切り替えて起動',
        ),
        reason(item.start_reason),
      ];
  }
}
