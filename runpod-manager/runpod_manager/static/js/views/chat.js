import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { Button, DemoResultTag, Empty, Note } from '../components/ui.js';
import { DetailFields, HiddenSettings, Item, More, Problems, RunSettings, ViewSwitch } from '../components/fields.js';
import { EvacuationBadge, SaveButton, UsedSettings } from '../components/results.js';
import { FilePicker, PickedFile, PrivacyNote } from '../components/inputs.js';
import { isPending, pickFile, submitForm } from '../actions.js';
import { clearSent, readForm, setValue } from '../forms.js';
import { service, store, update } from '../store.js';
import { bytes, clock } from '../lib/format.js';

const { br, div, form, h2, img, li, p, span, strong, ul } = tags;

// 送り終えたら文章と添付を空にする。詳細設定は、次のメッセージにも使えるように残す
async function send() {
  const sent = readForm('chat');
  const previews = sent.items.images.raw.map((image) => image.url);
  // 応答を待つ間に添付を外しても、会話で見られるようにする
  store.ui.sending.add(previews);
  try {
    const result = await submitForm('chat');
    if (!result?.data.job) return;
    update((s) => s.ui.chatPreviews.set(result.data.job, previews));
    clearSent('chat', sent);
  } finally {
    update((s) => s.ui.sending.delete(previews));
  }
}

function Message({ key, message }) {
  const mine = message.role === 'user';
  const previews = mine ? (store.ui.chatPreviews.get(message.job) ?? []) : [];
  const job = mine ? null : store.server.jobs.find((item) => item.id === message.job);
  return li(
    { key, class: `message message-${mine ? 'user' : 'ai'}` },
    p(
      { class: 'message-head' },
      strong(null, mine ? 'あなた' : '会話AI'),
      mine ? null : h(DemoResultTag),
      span(null, clock(message.at)),
    ),
    message.attachments.length
      ? ul(
          { class: 'message-files' },
          message.attachments.map((file, index) =>
            li(
              { key: index },
              previews[index] ? img({ src: previews[index], alt: file.name }) : h(Icon, { name: 'image' }),
              span({ class: 'file-name', translate: 'no' }, file.name),
              span({ class: 'file-size' }, bytes(file.size)),
            ),
          ),
        )
      : null,
    message.state === 'failed'
      ? p({ class: 'message-failed' }, h(Icon, { name: 'alert', size: 18 }), '返答に失敗しました。もう一度送信してください。')
      : p({ class: 'message-text' }, message.text, message.state === 'writing' ? span({ class: 'cursor', 'aria-hidden': 'true' }) : null),
    job?.settings.some((line) => line.changed) ? h(UsedSettings, { job, title: 'この返答の設定' }) : null,
  );
}

// 日本語変換の確定で送信しないようにする
function sendByKey(event) {
  if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
  event.preventDefault();
  event.target.form.requestSubmit();
}

function Attached({ images }) {
  return div(
    { class: 'attachments' },
    images.map((image, index) =>
      div(
        { key: image.url, class: 'attachment' },
        img({ src: image.url, alt: '' }),
        h(PickedFile, {
          file: image,
          onremove: () => setValue('chat', 'images', images.filter((_, i) => i !== index)),
        }),
      ),
    ),
  );
}

// 上限までの分だけを加える。収まらなかった画像は、プレビューを作らず、名前だけを案内に使う
function attach(files, images, limit) {
  const added = files.slice(0, limit - images.length);
  const next = [...images, ...added.map(pickFile)];
  const names = files.slice(added.length).map((file) => file.name);
  update((s) => {
    s.ui.leftOut = names.length ? { images: next, added: added.length, names } : null;
  });
  setValue('chat', 'images', next);
  // 上にプレビューが増えると、押したボタンの辺りは下へずれる。描画が終わってから、見える所まで動かす
  setTimeout(() => document.querySelector('.left-out')?.scrollIntoView({ block: 'nearest' }));
}

const NAMES_SHOWN = 3;

// 添付しなかった画像の案内。添付を変えるか送り終えるまで残す。名前はログには書かない
function LeftOut({ spec, images }) {
  const { leftOut } = store.ui;
  if (leftOut?.images !== images) return null;
  const { added, names } = leftOut;
  const rest = names.length - NAMES_SHOWN;
  return div(
    { class: 'left-out', role: 'alert' },
    h(
      Note,
      { icon: 'alert', tone: 'warn' },
      `画像は${spec.many}枚までです。今回選んだ${added + names.length}枚のうち、先頭の${added}枚を追加しました。`,
      br(null),
      '添付していない画像：',
      names.slice(0, NAMES_SHOWN).map((name, index) => span({ key: index, translate: 'no' }, `「${name}」`)),
      rest > 0 ? `ほか${rest}枚` : null,
    ),
  );
}

function AttachButton({ item, detail }) {
  const { spec, raw: images } = item;
  const full = images.length >= spec.many;
  return div(
    { id: 'chat-images-row', class: 'item item-file' },
    detail ? strong({ class: 'item-name', id: 'chat-images-name' }, spec.label) : null,
    detail ? p({ class: 'item-summary', id: 'chat-images-summary' }, spec.summary) : null,
    h(FilePicker, {
      id: 'chat-images',
      title: full ? `画像は${spec.many}枚まで` : '画像を添付',
      accept: spec.accept,
      multiple: true,
      disabled: full,
      name: detail ? 'chat-images-name' : null,
      description: detail ? 'chat-images-summary' : null,
      onpick: (files) => attach(files, images, spec.many),
    }),
    detail ? h(More, { spec }) : null,
  );
}

export function ChatPanel() {
  const { server, ui } = store;
  const { messages } = server.workspace;
  const read = readForm('chat');
  const { message, images } = read.items;
  const detail = ui.detail.chat;
  const reason = service('chat').job_reason;
  const history = server.files.find((file) => file.kind === 'conversation');
  return div(
    { class: `chat-layout${detail ? ' chat-layout-detail' : ''}` },
    div(
      { class: 'card chat' },
      messages.length
        ? ul(
            { class: 'messages', id: 'messages', role: 'log', 'aria-label': '会話', tabindex: '0' },
            messages.map((item) => h(Message, { key: item.id, message: item })),
          )
        : div({ class: 'chat-empty' }, h(Empty, null, 'まだ会話はありません。下の欄に日本語で入力してください。')),
      history
        ? div(
            { class: 'chat-history' },
            span(null, '会話履歴'),
            h(EvacuationBadge, { file: history }),
            h(SaveButton, { file: history }),
          )
        : null,
      div({ class: 'card-head composer-head' }, h2(null, '入力'), h(ViewSwitch, { service: 'chat' })),
      form(
        {
          class: 'composer',
          novalidate: true,
          onsubmit: (event) => {
            event.preventDefault();
            if (!reason) send();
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
        h(LeftOut, { spec: images.spec, images: images.raw }),
        div(
          { class: 'composer-actions' },
          h(AttachButton, { item: images, detail }),
          h(
            Button,
            {
              type: 'submit',
              variant: 'primary',
              icon: 'send',
              busy: isPending('jobs/submit:chat'),
              disabled: Boolean(reason),
              'data-act': 'submit-chat',
            },
            '送信',
          ),
        ),
        reason ? p({ class: 'form-reason' }, reason) : null,
        h(Problems, { read }),
        detail ? null : h(HiddenSettings, { read }),
        h(RunSettings, { read }),
        h(PrivacyNote),
      ),
    ),
    detail ? div({ class: 'card chat-detail' }, h(DetailFields, { read })) : null,
  );
}

// 新しい返答に合わせて下へ送る。読み返しているときは動かさない
let lastHeight = 0;

export function followMessages() {
  const box = document.getElementById('messages');
  if (!box) {
    lastHeight = 0;
    return;
  }
  if (box.scrollHeight === lastHeight) return;
  const reading = lastHeight - box.scrollTop - box.clientHeight > 80;
  if (!lastHeight || !reading) box.scrollTop = box.scrollHeight;
  lastHeight = box.scrollHeight;
}
