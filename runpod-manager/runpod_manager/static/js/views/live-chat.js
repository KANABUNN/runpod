// 実モデル用の会話の画面。入力欄、詳細設定、添付の部品は、デモの会話と同じものを使う。

import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { Button, Empty, Meter, Note } from '../components/ui.js';
import { DetailFields, HiddenSettings, Item, Problems, RunSettings, ViewSwitch } from '../components/fields.js';
import { UsedSettings } from '../components/results.js';
import { TransferNote } from '../components/inputs.js';
import { AttachButton, Attached, MessageFiles, sendByKey, showLeftOut } from './chat.js';
import { isPending, openDialog, pickFile } from '../actions.js';
import { SENDING, cancelJob, hasDraft, restore, sendChat, stopSending } from '../conversation.js';
import { readForm, setValue } from '../forms.js';
import { service, store, update } from '../store.js';
import { bytes, clock, count, mebibytes } from '../lib/format.js';

const { br, div, form, h2, li, p, span, strong, ul } = tags;

export function LiveChatPanel() {
  const { server, ui } = store;
  const { messages } = server.workspace;
  const read = readForm('chat');
  const detail = ui.detail.chat;
  return div(
    { class: `chat-layout${detail ? ' chat-layout-detail' : ''}` },
    div(
      { class: 'card chat' },
      h(ChatHead),
      messages.length
        ? div(
            { class: 'talk' },
            ul(
              { class: 'messages', id: 'messages', role: 'log', 'aria-label': '会話', tabindex: '0' },
              messages.map((item) => h(item.role === 'user' ? Question : Answer, { key: item.id, message: item })),
            ),
            h(ReplyBar),
          )
        : div(
            { class: 'chat-empty' },
            h(Empty, null, 'まだ会話はありません。下の欄に日本語で入力するか、画像を添えて質問してください。'),
          ),
      div({ class: 'card-head composer-head' }, h2(null, '入力'), h(ViewSwitch, { service: 'chat' })),
      h(Composer, { read, detail }),
    ),
    detail ? div({ class: 'card chat-detail' }, h(DetailFields, { read })) : null,
  );
}

// --- 会話の見出し -------------------------------------------------------

function ChatHead() {
  const { jobs, workspace } = store.server;
  const { context, conversation, images, messages } = workspace;
  const active = jobs.some((job) => job.status === 'running' || job.status === 'queued');
  const use = context.used === null ? null : `${count(context.used)} / ${count(context.window)} トークン`;
  return div(
    { class: 'chat-head' },
    h2(null, '会話'),
    use
      ? div(
          { class: 'chat-use', title: '前の返答までに使った量です。画像と基本指示も含みます。' },
          span(null, '文脈枠'),
          h(Meter, { value: context.used, max: context.window, name: '文脈枠の使用量', text: use, warnAt: 0.75 }),
          span(null, use),
        )
      : null,
    images.count ? span({ class: 'chat-images' }, `会話の画像 ${images.count}枚（${bytes(images.bytes)}）`) : null,
    h(
      Button,
      {
        variant: 'small',
        icon: 'chat',
        disabled: !store.online || !messages.length || active,
        title: active ? '返答が終わるか、中断すると始められます。' : null,
        onclick: () => openDialog({ type: 'new-chat', conversation }),
        'data-act': 'new-chat',
      },
      '新しい会話',
    ),
  );
}

// --- メッセージ ---------------------------------------------------------

const MessageHead = ({ name, at }) => p({ class: 'message-head' }, strong(null, name), span(null, clock(at)));

const jobOf = (message) => store.server.jobs.find((job) => job.id === message.job);

function Question({ key, message }) {
  const previews = (store.ui.sent.get(message.job) ?? []).map((image) => image.url);
  const turned = message.attachments.filter((file) => file.turned).length;
  return li(
    { key, class: 'message message-user' },
    h(MessageHead, { name: 'あなた', at: message.at }),
    h(MessageFiles, { files: message.attachments, previews }),
    turned
      ? p(
          { class: 'message-note' },
          h(Icon, { name: 'info', size: 18 }),
          `${turned}枚の画像には、撮影時の向きの情報があります。AIには向きを直さずに渡すため、横向きに見えていることがあります。`,
        )
      : null,
    message.text ? p({ class: 'message-text' }, message.text) : null,
    message.state === 'queued' ? h(Waiting, { message }) : null,
    message.state === 'cancelled'
      ? [
          p({ class: 'message-note' }, h(Icon, { name: 'close', size: 18 }), '取り消しました。AIには送っていません。'),
          h(RestoreButton, { message }),
        ]
      : null,
  );
}

const Waiting = ({ message }) =>
  div(
    { class: 'message-waiting' },
    span(null, h(Icon, { name: 'clock', size: 18 }), 'いまの返答が終わるのを待っています'),
    h(
      Button,
      {
        variant: 'small',
        disabled: !store.online || isPending(`cancel:${message.job}`),
        onclick: () => cancelJob(message.job),
        'data-act': 'cancel-waiting',
      },
      '取り消す',
    ),
  );

function Answer({ key, message }) {
  const job = jobOf(message);
  const writing = message.state === 'writing';
  return li(
    { key, class: 'message message-ai' },
    h(MessageHead, { name: '会話AI', at: message.at }),
    message.text || writing
      ? p({ class: 'message-text' }, message.text, writing ? span({ class: 'cursor', 'aria-hidden': 'true' }) : null)
      : null,
    message.state === 'failed' ? h(Failed, { message, job }) : null,
    message.state === 'interrupted' ? h(Interrupted, { message }) : null,
    message.state === 'done' && job?.note
      ? p({ class: 'message-note' }, h(Icon, { name: 'info', size: 18 }), job.note)
      : null,
    job?.settings.some((line) => line.changed) ? h(UsedSettings, { job, title: 'この返答の設定' }) : null,
  );
}

// 途中までの文章は読めるように残すが、次の会話には含めない
const NOT_KEPT = '上の文章は途中までです。この質問と返答は、続きの会話には含めません。';

function Failed({ message, job }) {
  const [cause, remedy] = job?.failure ?? ['', ''];
  return div(
    { class: 'message-end' },
    p({ class: 'message-failed' }, h(Icon, { name: 'alert', size: 18 }), '返答に失敗しました'),
    cause ? p(null, cause) : null,
    message.text ? p(null, NOT_KEPT) : null,
    remedy ? p(null, remedy) : null,
    h(RestoreButton, { message }),
  );
}

const Interrupted = ({ message }) =>
  div(
    { class: 'message-end' },
    p({ class: 'message-note' }, h(Icon, { name: 'end', size: 18 }), '中断しました'),
    p(null, message.text ? NOT_KEPT : 'この質問は、続きの会話には含めません。'),
    h(RestoreButton, { message }),
  );

// 質問の文章と画像を、入力欄に戻す。書きかけの入力があるときは、上書きしないように押せなくする
function RestoreButton({ message }) {
  const question = store.server.workspace.messages.find((item) => item.job === message.job && item.role === 'user');
  const blocked = hasDraft();
  return div(
    { class: 'message-again' },
    h(
      Button,
      {
        variant: 'small',
        icon: 'undo',
        disabled: blocked || !store.online,
        onclick: () => restore(question),
        'data-act': 'restore-question',
      },
      '入力欄に戻す',
    ),
    blocked ? span({ class: 'form-reason' }, '書きかけの入力を送るか消すと、戻せます。') : null,
  );
}

// --- 返答の途中 ---------------------------------------------------------

function ReplyBar() {
  const { jobs, workspace } = store.server;
  const job = jobs.find((item) => item.status === 'running');
  if (!job) return null;
  const answer = workspace.messages.find((item) => item.job === job.id && item.role === 'assistant');
  const text = !store.online
    ? '管理画面サーバーに接続できないため、返答の続きは確認できません。'
    : job.stopping
      ? '中断しています。推論サーバーの処理が止まったことを確かめています。'
      : answer?.text
        ? '返答を書いています。'
        : '返答を待っています。画像や長い会話があると、書き始めるまでに時間がかかります。';
  return div(
    { class: 'reply-bar' },
    span(
      { role: 'status' },
      h(Icon, store.online ? { spin: true, size: 20 } : { name: 'question', size: 20 }),
      span(null, text),
    ),
    h(
      Button,
      {
        icon: 'end',
        disabled: !store.online || job.stopping,
        busy: isPending(`cancel:${job.id}`),
        onclick: () => cancelJob(job.id),
        'data-act': 'stop-reply',
      },
      '返答を中断',
    ),
  );
}

// --- 入力 ---------------------------------------------------------------

function Composer({ read, detail }) {
  const { message, images } = read.items;
  const reason = service('chat').job_reason;
  return form(
    {
      class: 'composer',
      novalidate: true,
      onsubmit: (event) => {
        event.preventDefault();
        if (!reason) sendChat();
      },
    },
    images.raw.length ? h(Attached, { images: images.raw }) : null,
    h(Item, {
      key: 'message',
      read,
      item: message,
      detail,
      hint: 'Ctrl＋Enterで送信、Enterで改行します。',
      onkeydown: sendByKey,
    }),
    h(LeftOut, { images: images.raw }),
    div(
      { class: 'composer-actions' },
      h(AttachButton, { item: images, detail, onpick: (files) => attach(files, images) }),
      h(
        Button,
        {
          type: 'submit',
          variant: 'primary',
          icon: 'send',
          busy: isPending(SENDING),
          disabled: Boolean(reason),
          'data-act': 'submit-chat',
        },
        '送信',
      ),
    ),
    h(Sending),
    reason ? p({ class: 'form-reason' }, reason) : null,
    h(Problems, { read }),
    detail ? null : h(HiddenSettings, { read }),
    h(RunSettings, { read }),
    h(TransferNote, { limits: images.spec.transfer.text }),
  );
}

function Sending() {
  const { attempt } = store.ui;
  if (!attempt?.step || !isPending(SENDING)) return null;
  return div(
    { class: 'sending' },
    span({ role: 'status' }, h(Icon, { spin: true, size: 18 }), span(null, attempt.step)),
    attempt.stop
      ? h(Button, { variant: 'small', icon: 'close', onclick: stopSending, 'data-act': 'stop-sending' }, '送信をやめる')
      : null,
  );
}

// --- 添付 ---------------------------------------------------------------

// 送る前に分かる問題は、選んだときに知らせる。画像の中身は、届いた後にサーバーが確かめる
function problemOf(file, held, { accept, transfer }) {
  const total = held.reduce((sum, image) => sum + image.size, 0);
  // 種類を見分けられないファイルは、ここでは断らない
  if (file.type && !accept.split(',').includes(file.type)) return 'JPEGでもPNGでもありません';
  if (!file.size) return '中身が空です';
  if (file.size > transfer.file_bytes) return `1枚の上限（${mebibytes(transfer.file_bytes)}）を超えています`;
  if (held.length >= transfer.count) return `${transfer.count}枚を超えます`;
  if (total + file.size > transfer.request_bytes) return `合計の上限（${mebibytes(transfer.request_bytes)}）を超えます`;
  return null;
}

function attach(files, { spec, raw: images }) {
  const next = [...images];
  const refused = [];
  for (const file of files) {
    const why = problemOf(file, next, spec);
    if (why) refused.push({ name: file.name, why });
    else next.push(pickFile(file));
  }
  update((s) => {
    s.ui.leftOut = refused.length ? { images: next, refused } : null;
  });
  setValue('chat', 'images', next);
  showLeftOut();
}

const SHOWN = 4;

// 添付しなかった画像と、その理由。添付を変えるか送り終えるまで残す
function LeftOut({ images }) {
  const { leftOut } = store.ui;
  if (leftOut?.images !== images) return null;
  const { refused } = leftOut;
  const rest = refused.length - SHOWN;
  return div(
    { class: 'left-out', role: 'alert' },
    h(
      Note,
      { icon: 'alert', tone: 'warn' },
      `${refused.length}件は添付していません。`,
      refused
        .slice(0, SHOWN)
        .map(({ name, why }, index) => [br({ key: `br-${index}` }), span({ key: index, translate: 'no' }, `「${name}」`), `：${why}`]),
      rest > 0 ? [br(null), `ほか${rest}件`] : null,
    ),
  );
}
