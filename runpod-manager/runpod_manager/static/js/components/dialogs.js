import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { EvacuationBadge } from './results.js';
import { Button, ModeTag, Progress } from './ui.js';
import {
  closeDialog,
  confirmEnd,
  confirmPodStop,
  confirmSwitch,
  isPending,
  requestStart,
  run,
  saveFiles,
} from '../actions.js';
import { startNewConversation } from '../conversation.js';
import { forget, remember } from '../seen.js';
import { live, service, store, update } from '../store.js';
import { bytes } from '../lib/format.js';

const { dialog, div, h2, input, label, li, p, span, strong, ul } = tags;

// 標準の<dialog>を使い、フォーカスの閉じ込め・Escで戻る・閉じた後の復帰はブラウザーに任せる
function Dialog({ title, tone = 'plain', children, actions }) {
  return dialog(
    {
      class: `dialog dialog-${tone}`,
      'aria-labelledby': 'dialog-title',
      'aria-describedby': 'dialog-body',
      onmount: (el) => el.showModal(),
      onunmount: (el) => {
        el.close();
        // 開いたボタンが消えていたら、本文の先頭へ戻す
        setTimeout(() => {
          if (document.activeElement === document.body) document.getElementById('main')?.focus();
        });
      },
      oncancel: (event) => {
        event.preventDefault();
        closeDialog();
      },
      onclose: (event) => {
        if (event.target.isConnected) closeDialog();
      },
    },
    div(
      { class: 'dialog-head' },
      h2({ id: 'dialog-title' }, title),
      h(ModeTag),
    ),
    div(
      { class: 'dialog-body', id: 'dialog-body' },
      children,
      store.ui.dialog?.error
        ? p({ class: 'dialog-error', role: 'alert' }, h(Icon, { name: 'alert' }), span(null, store.ui.dialog.error))
        : null,
    ),
    div({ class: 'dialog-actions' }, actions),
  );
}

const Back = ({ label = '戻る' }) =>
  h(Button, { onclick: closeDialog, autofocus: true, 'data-act': 'dialog-back' }, label);

const Point = ({ icon = 'check', tone, children }) =>
  li(
    { class: tone ? `point point-${tone}` : 'point' },
    h(Icon, { name: icon, size: 20 }),
    span(null, children),
  );

const Continues = () =>
  h(Point, { icon: 'meter', tone: 'cost' }, strong(null, 'Podは稼働中のままです。利用料金は続きます。'));

// --- AIの切替 ---------------------------------------------------------

function SwitchDialog({ target: targetId }) {
  const { server } = store;
  const target = service(targetId);
  const current = server.current ? service(server.current) : null;
  const busy = isPending('ai/start');

  // 確認している間に、ほかの操作で状態が変わった場合
  if (server.current === targetId) {
    return h(
      Dialog,
      { title: `「${target.name}」は${target.label}です`, actions: h(Back, { label: '閉じる' }) },
      p(null, 'すでに起動の操作が行われています。切り替えは必要ありません。'),
    );
  }
  if (!current) {
    return h(
      Dialog,
      {
        title: `「${target.name}」を起動しますか？`,
        actions: [
          h(Back),
          h(
            Button,
            {
              variant: 'primary',
              icon: 'play',
              busy,
              disabled: Boolean(target.start_reason),
              onclick: () => {
                closeDialog();
                requestStart(targetId);
              },
            },
            '起動する',
          ),
        ],
      },
      p(null, target.start_reason ?? '状態が変わりました。いま動いているAIはありません。'),
    );
  }

  if (current.active_jobs) return h(WaitDialog, { current, target, busy });

  return h(
    Dialog,
    {
      title: `「${target.name}」へ切り替えますか？`,
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'swap',
            busy,
            disabled: Boolean(target.start_reason),
            onclick: () => confirmSwitch(targetId, current.id, false),
            'data-act': 'confirm-switch',
          },
          '終了して切り替える',
        ),
      ],
    },
    div(
      { class: 'swap' },
      div({ class: 'swap-item' }, span(null, '終了するAI'), strong(null, current.name)),
      h(Icon, { name: 'next', size: 28 }),
      div({ class: 'swap-item swap-to' }, span(null, '起動するAI'), strong(null, target.name)),
    ),
    ul(
      { class: 'points' },
      h(Point, null, `「${current.name}」を終了し、VRAMが空いたことを確かめてから起動します。`),
      h(Point, null, '会話の履歴と成果物は、一時領域に残ります。'),
      h(Continues),
    ),
    target.start_reason ? p({ class: 'dialog-warning' }, target.start_reason) : null,
  );
}

function WaitDialog({ current, target, busy }) {
  const { server } = store;
  const running = server.jobs.find((job) => job.status === 'running');
  const { reservation } = server;
  const replacing = reservation && reservation.target !== target.id;
  return h(
    Dialog,
    {
      title: `「${current.name}」は処理中です`,
      actions: [
        h(Back, { label: '戻る（切り替えない）' }),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'clock',
            busy,
            onclick: () => confirmSwitch(target.id, current.id, true),
            'data-act': 'confirm-wait',
          },
          '完了を待って切り替える',
        ),
      ],
    },
    running
      ? div(
          { class: 'dialog-job' },
          span(null, running.title),
          h(Progress, { value: running.progress, name: '処理の進み具合' }),
          span(null, `処理中 ${server.queue.running}件・待ち ${server.queue.waiting}件`),
        )
      : null,
    ul(
      { class: 'points' },
      h(Point, { icon: 'lock' }, '実行中の処理は中断しません。'),
      h(
        Point,
        { icon: 'clock' },
        `待つ場合は、すべての処理が終わってから「${target.name}」へ切り替えます。それまでは予約を取り消せます。`,
      ),
      replacing
        ? h(
            Point,
            { icon: 'swap' },
            `いまの予約「${service(reservation.target).name}」は、「${target.name}」に変わります。`,
          )
        : null,
      h(Continues),
    ),
  );
}

// --- AIの終了 ---------------------------------------------------------

function EndDialog({ target: targetId }) {
  const target = service(targetId);
  return h(
    Dialog,
    {
      title: `「${target.name}」を終了しますか？`,
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'end',
            busy: isPending('ai/end'),
            disabled: Boolean(target.end_reason),
            onclick: () => confirmEnd(targetId),
            'data-act': 'confirm-end',
          },
          'AIを終了する',
        ),
      ],
    },
    ul(
      { class: 'points' },
      h(Point, { icon: 'end' }, 'AIだけを終了し、VRAMを空けます。Podは停止しません。'),
      h(Point, null, '会話の履歴と成果物は、一時領域に残ります。'),
      h(Continues),
    ),
    p({ class: 'dialog-hint' }, '料金の加算を止めるには、別の操作「Podを停止」を使います。'),
    target.end_reason ? p({ class: 'dialog-warning' }, target.end_reason) : null,
  );
}

// 実モデル用。起動の途中でやめることも、返答を中断して終えることもできる
function LiveEndDialog({ target: targetId }) {
  const target = service(targetId);
  const starting = target.state === 'starting';
  const busy = target.active_jobs > 0;
  const [title, action] = starting
    ? [`「${target.name}」の起動をやめますか？`, '起動をやめる']
    : busy
      ? ['返答の途中です。中断して終了しますか？', '中断して終了する']
      : [`「${target.name}」を終了しますか？`, 'AIを終了する'];
  return h(
    Dialog,
    {
      title,
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'end',
            busy: isPending('ai/end'),
            disabled: Boolean(target.end_reason),
            onclick: () => confirmEnd(targetId, busy),
            'data-act': 'confirm-end',
          },
          action,
        ),
      ],
    },
    ul(
      { class: 'points' },
      busy
        ? h(Point, { icon: 'alert', tone: 'warn' }, '書いている途中の返答と、待っている質問を中断します。')
        : null,
      h(Point, { icon: 'end' }, 'この画面が起動した推論サーバーだけを終了し、VRAMが空いたことを確かめます。Podは停止しません。'),
      h(Point, null, '会話と画像は、管理画面が動いている間だけ残ります。AIを起動し直すと、続きから使えます。'),
      h(Point, { icon: 'meter', tone: 'cost' }, strong(null, store.meta.stop_notice)),
    ),
    target.end_reason ? p({ class: 'dialog-warning' }, target.end_reason) : null,
  );
}

// --- 新しい会話（実モデル用） ---------------------------------------------

function NewChatDialog({ conversation }) {
  return h(
    Dialog,
    {
      title: '新しい会話を始めますか？',
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'chat',
            busy: isPending('chat/new'),
            onclick: () => startNewConversation(conversation),
            'data-act': 'confirm-new-chat',
          },
          '新しい会話を始める',
        ),
      ],
    },
    ul(
      { class: 'points' },
      h(Point, { icon: 'alert', tone: 'warn' }, 'いまの会話の履歴と画像を、Podのメモリーから消します。元には戻せません。'),
      h(Point, null, '書きかけの入力と詳細設定は、そのまま残ります。'),
    ),
  );
}

// --- Podの停止 --------------------------------------------------------

function StopDialog({ acknowledgedFor }) {
  const { server } = store;
  const unsaved = server.files.filter((file) => server.unsaved.includes(file.id));
  const ids = unsaved.map((file) => file.id);
  const unconfirmed = unsaved.some((file) => file.evacuation === 'unconfirmed');
  // 確認したあとで成果物が増えたり、同じファイルの中身が変わったりしたら、もう一度確認してもらう
  const list = unsaved.map((file) => `${file.id}:${file.version}:${file.evacuation}`).join(',');
  const acknowledged = acknowledgedFor === list;
  const blockers = server.pod.stop_blockers;
  const running = server.current ? service(server.current) : null;
  const ready = !blockers.length && (!ids.length || acknowledged);
  return h(
    Dialog,
    {
      title: 'Podを停止しますか？（模擬）',
      tone: 'danger',
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'danger',
            icon: 'power',
            busy: isPending('pod/stop'),
            disabled: !ready,
            onclick: () => confirmPodStop(server.instance, unsaved),
            'data-act': 'confirm-stop',
          },
          'Podを停止する（模擬）',
        ),
      ],
    },
    p(
      null,
      `Pod「${server.pod.name}」を停止します。停止を確認できると、料金の加算が止まります。`,
      running ? `起動中の「${running.name}」も終了します。` : null,
    ),
    div(
      { class: `check-block${blockers.length ? ' check-ng' : ''}` },
      strong(null, h(Icon, { name: blockers.length ? 'alert' : 'check', size: 20 }), '処理の状況'),
      blockers.length
        ? ul(null, blockers.map((text, index) => li({ key: index }, text)))
        : p(null, '処理中・待ち・転送中のものはありません。'),
    ),
    div(
      { class: `check-block${ids.length ? ' check-ng' : ''}` },
      strong(null, h(Icon, { name: ids.length ? 'alert' : 'check', size: 20 }), '未保存の成果物'),
      ids.length
        ? [
            p(null, `${ids.length}件あります。停止すると一時領域から消え、元に戻せません。`),
            ul(
              { class: 'unsaved-list' },
              unsaved.map((file) =>
                li(
                  { key: file.id },
                  span({ class: 'file-name', translate: 'no' }, file.name),
                  span({ class: 'file-size' }, bytes(file.size_bytes)),
                  file.evacuation === 'unconfirmed' ? h(EvacuationBadge, { file }) : null,
                ),
              ),
            ),
            unconfirmed
              ? p(null, '「保存未確認」のものは、手元に残っているとは限りません。保存先で中身を確かめてください。')
              : null,
            h(
              Button,
              {
                icon: 'save',
                busy: isPending(`save:${ids.join(',')}`),
                disabled: Boolean(server.pod.blocked_reason) || server.transfers.length > 0,
                onclick: () => saveFiles(ids),
                'data-act': 'save-all',
              },
              ids.length > 1 ? `${ids.length}件をまとめて手元に保存（ZIP）` : '手元に保存',
            ),
            acknowledgedFor && !acknowledged
              ? p(
                  { class: 'dialog-warning', role: 'alert' },
                  '確認した後に、未保存の成果物が変わりました。いまの一覧を確かめ、もう一度チェックを入れてください。',
                )
              : null,
            h(LossCheckbox, { list, count: ids.length, checked: acknowledged }),
          ]
        : p(null, 'ありません。'),
    ),
    p({ class: 'dialog-hint' }, '停止したPodの起動は、Runpodコンソールで行います。この画面からは起動できません。'),
  );
}

// 消えてもかまわないという確認。チェックを入れた人が見ていた一覧についての確認として覚える
function LossCheckbox({ list, count, checked }) {
  const key = 'pod/stop';
  const seen = remember(key, list);
  return label(
    { class: 'checkbox' },
    input({
      type: 'checkbox',
      checked,
      onchange: (event) =>
        update((s) => {
          s.ui.dialog = { ...s.ui.dialog, acknowledgedFor: event.target.checked ? seen() : undefined };
        }),
      onunmount: () => forget(key),
    }),
    span(null, `保存せずに停止し、${count}件が消えてもかまいません`),
  );
}

// --- デモの初期化 -----------------------------------------------------

function ResetDialog() {
  return h(
    Dialog,
    {
      title: 'デモを初期化しますか？',
      actions: [
        h(Back),
        h(
          Button,
          {
            variant: 'primary',
            icon: 'refresh',
            busy: isPending('demo/reset'),
            onclick: () => run('demo/reset'),
            'data-act': 'confirm-reset',
          },
          '初期化する',
        ),
      ],
    },
    p(null, '料金、設定、ログ、会話、成果物をすべて消し、「Podは稼働中・AIは未起動」の状態に戻します。'),
    p({ class: 'dialog-hint' }, '手元に保存したファイルは残ります。'),
  );
}

const DIALOGS = {
  switch: SwitchDialog,
  end: live ? LiveEndDialog : EndDialog,
  'new-chat': NewChatDialog,
  stop: StopDialog,
  reset: ResetDialog,
};

export function DialogHost() {
  const current = store.ui.dialog;
  if (!current || !store.online) return null;
  return div(
    { key: `${current.type}-${current.target ?? ''}`, class: 'dialog-host' },
    h(DIALOGS[current.type], current),
  );
}
