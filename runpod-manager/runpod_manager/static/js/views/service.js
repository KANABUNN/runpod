import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { AiBadge, Button } from '../components/ui.js';
import { Results } from '../components/results.js';
import {
  DetailFields,
  HiddenSettings,
  ignoreEnter,
  Item,
  Problems,
  RunSettings,
  ViewSwitch,
} from '../components/fields.js';
import { ChatPanel } from './chat.js';
import { isPending, openDialog, requestStart, submitForm } from '../actions.js';
import { formOf, readForm } from '../forms.js';
import { isKnown, service, store } from '../store.js';

const { a, div, form, h1, h2, p, section, span } = tags;

export function ServiceView({ id }) {
  const item = service(id);
  const known = isKnown();
  const usable = known && (item.state === 'ready' || item.state === 'busy');
  return div(
    { class: 'view' },
    a({ class: 'back', href: '#/ai' }, h(Icon, { name: 'back', size: 18 }), 'AI一覧'),
    div(
      { class: 'service-head' },
      div({ class: 'ai-icon' }, h(Icon, { name: id, size: 28 })),
      div(
        { class: 'service-title' },
        h1({ tabindex: '-1' }, item.name),
        p(null, span({ class: 'model', translate: 'no' }, item.model), span(null, `実機では ${item.runtime} を使う予定です`)),
      ),
      h(AiBadge, { service: item, known, large: true }),
      usable
        ? h(
            Button,
            {
              icon: 'end',
              disabled: Boolean(item.end_reason),
              title: item.end_reason,
              onclick: () => openDialog({ type: 'end', target: id }),
              'data-act': 'end-ai',
            },
            'AIを終了',
          )
        : null,
    ),
    usable ? null : h(Gate, { item, known }),
    id === 'chat'
      ? h(ChatPanel)
      : div(
          { class: `workbench${store.ui.detail[id] ? ' workbench-detail' : ''}` },
          section(
            { class: 'card', 'aria-labelledby': 'form-title' },
            div({ class: 'card-head' }, h2({ id: 'form-title' }, '入力'), h(ViewSwitch, { service: id })),
            h(JobForm, { id }),
          ),
          section({ class: 'card', 'aria-labelledby': 'result-title' }, h2({ id: 'result-title' }, '結果'), h(Results, { service: id })),
        ),
  );
}

// まだ使えないときの案内。入力欄は使えるままにし、先に書いておけるようにする
function Gate({ item, known }) {
  const moving = item.state === 'starting' || item.state === 'ending';
  const { operation } = store.server;
  const text = !known
    ? `状態を確認できません。最後の確認では「${item.label}」でした。`
    : moving
      ? `${item.label}です。（${operation?.number ?? 1}/${operation?.stages.length ?? 1}）準備ができると実行できます。`
      : item.start_reason ?? item.note ?? 'いまは起動していません。入力は先に済ませておけます。';
  const switching = item.start_mode === 'switch' || item.start_mode === 'wait';
  return div(
    { class: 'gate' },
    h(Icon, moving && known ? { spin: true, size: 24 } : { name: known ? 'info' : 'question', size: 24 }),
    p(null, text),
    known && !moving && item.state !== 'not_installed'
      ? h(
          Button,
          {
            variant: 'primary',
            icon: switching ? 'swap' : 'play',
            disabled: Boolean(item.start_reason) || isPending('ai/start'),
            onclick: () => requestStart(item.id),
            'data-act': `start-${item.id}`,
          },
          switching ? '切り替えて起動' : '起動',
        )
      : null,
  );
}

// --- 入力フォーム -----------------------------------------------------

const ACTIONS = {
  tts: '読み上げを作成',
  image_new: '画像を生成',
  image_edit: '画像を編集',
  music: '楽曲を作成',
  score: '譜面にする',
};

// 入力欄の並びは、サーバーから届く定義で決まる。簡易と詳細で同じ部品を使うので、
// 表示を切り替えても、入力途中の文章やプレビューはそのまま残る
function JobForm({ id }) {
  const formId = formOf(id);
  const read = readForm(formId);
  const detail = store.ui.detail[id];
  const reason = service(id).job_reason;
  return form(
    {
      class: 'job-form',
      novalidate: true,
      onkeydown: ignoreEnter,
      onsubmit: (event) => {
        event.preventDefault();
        if (!reason) submitForm(formId);
      },
    },
    read.list
      .filter((item) => !item.spec.advanced)
      .map((item) =>
        // 作り方の選択だけは、新規生成と編集で同じ部品を使い続ける
        h(Item, { key: item.spec.key === 'mode' ? 'mode' : `${formId}-${item.spec.key}`, read, item, detail }),
      ),
    detail ? h(DetailFields, { read }) : h(HiddenSettings, { read }),
    h(Problems, { read }),
    h(RunSettings, { read }),
    div(
      { class: 'form-actions' },
      h(
        Button,
        {
          type: 'submit',
          variant: 'primary',
          icon: 'play',
          busy: isPending(`jobs/submit:${id}`),
          disabled: Boolean(reason),
          'data-act': `submit-${id}`,
        },
        ACTIONS[formId],
      ),
      reason ? span({ class: 'form-reason' }, reason) : null,
    ),
  );
}
