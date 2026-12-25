import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { Button, DemoResultTag, Empty, Field } from '../components/ui.js';
import { EvacuationBadge, SaveButton } from '../components/results.js';
import { FilePicker, PickedFile, PrivacyNote } from '../components/inputs.js';
import { fileInfo, isPending, pickFile, submitJob } from '../actions.js';
import { service, store, update } from '../store.js';
import { bytes, clock } from '../lib/format.js';

const { div, form, img, li, p, span, strong, textarea, ul } = tags;

const setDraft = (change) => update((s) => Object.assign(s.ui.drafts.chat, change));

async function send() {
  const { message, images } = store.ui.drafts.chat;
  const result = await submitJob('chat', { message, images: images.map(fileInfo) });
  if (!result?.data.job) return;
  update((s) => {
    s.ui.chatPreviews.set(result.data.job, images.map((image) => image.url));
    s.ui.drafts.chat = { message: '', images: [] };
  });
}

function Message({ key, message }) {
  const mine = message.role === 'user';
  const previews = mine ? (store.ui.chatPreviews.get(message.job) ?? []) : [];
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
  );
}

export function ChatPanel() {
  const { server, ui, meta } = store;
  const { message, images } = ui.drafts.chat;
  const { messages } = server.workspace;
  const reason = service('chat').job_reason;
  const history = server.files.find((file) => file.kind === 'conversation');
  const limit = meta.limits.chat_message;
  const full = images.length >= meta.limits.chat_images;
  const empty = !message.trim() && !images.length;
  return div(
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
    form(
      {
        class: 'composer',
        onsubmit: (event) => {
          event.preventDefault();
          if (!reason && !empty) send();
        },
      },
      images.length
        ? div(
            { class: 'attachments' },
            images.map((image, index) =>
              div(
                { key: image.url, class: 'attachment' },
                img({ src: image.url, alt: '' }),
                h(PickedFile, {
                  file: image,
                  onremove: () => setDraft({ images: images.filter((_, i) => i !== index) }),
                }),
              ),
            ),
          )
        : null,
      h(
        Field,
        {
          id: 'chat-message',
          title: 'メッセージ',
          counter: `${message.length} / ${limit}`,
          error: ui.errors.chat,
          hint: 'Ctrl＋Enterで送信、Enterで改行します。',
        },
        textarea({
          id: 'chat-message',
          rows: 3,
          maxlength: limit,
          value: message,
          placeholder: '例：この文章を、やさしい日本語に直してください。',
          'aria-describedby': 'chat-message-hint',
          oninput: (event) => setDraft({ message: event.target.value }),
          onkeydown: (event) => {
            // 日本語変換の確定で送信しないようにする
            if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
            event.preventDefault();
            event.target.form.requestSubmit();
          },
        }),
      ),
      div(
        { class: 'composer-actions' },
        h(FilePicker, {
          id: 'chat-images',
          title: full ? `画像は${meta.limits.chat_images}枚まで` : '画像を添付',
          accept: 'image/*',
          multiple: true,
          disabled: full,
          onpick: (files) =>
            setDraft({ images: [...images, ...files.map(pickFile)].slice(0, meta.limits.chat_images) }),
        }),
        h(
          Button,
          {
            type: 'submit',
            variant: 'primary',
            icon: 'send',
            busy: isPending('jobs/submit:chat'),
            disabled: Boolean(reason) || empty,
            'data-act': 'submit-chat',
          },
          '送信',
        ),
      ),
      reason ? p({ class: 'form-reason' }, reason) : null,
      h(PrivacyNote),
    ),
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
