import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { AiBadge, Button, Field } from '../components/ui.js';
import { Results } from '../components/results.js';
import { Choices, FilePicker, PickedFile, PrivacyNote } from '../components/inputs.js';
import { ChatPanel } from './chat.js';
import { fileInfo, isPending, openDialog, pickFile, requestStart, submitJob } from '../actions.js';
import { isKnown, service, store, update } from '../store.js';

const { a, audio, div, form, h1, h2, img, p, section, span, strong, textarea } = tags;

const setDraft = (id, change) => update((s) => Object.assign(s.ui.drafts[id], change));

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
          { class: 'workbench' },
          section({ class: 'card', 'aria-labelledby': 'form-title' }, h2({ id: 'form-title' }, '入力'), h(FORMS[id])),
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

function JobForm({ id, action, params, disabled, children }) {
  const reason = service(id).job_reason;
  return form(
    {
      class: 'job-form',
      onsubmit: (event) => {
        event.preventDefault();
        if (!reason) submitJob(id, params());
      },
    },
    children,
    div(
      { class: 'form-actions' },
      h(
        Button,
        {
          type: 'submit',
          variant: 'primary',
          icon: 'play',
          busy: isPending(`jobs/submit:${id}`),
          disabled: Boolean(reason) || disabled,
          'data-act': `submit-${id}`,
        },
        action,
      ),
    ),
    reason ? p({ class: 'form-reason' }, reason) : null,
  );
}

function TextField({ service: id, name, title, limit, rows, placeholder, hint, required }) {
  const value = store.ui.drafts[id][name];
  const fieldId = `${id}-${name}`;
  return h(
    Field,
    { id: fieldId, title: required ? title : `${title}（なくても可）`, counter: `${value.length} / ${limit}`, hint },
    textarea({
      id: fieldId,
      rows,
      maxlength: limit,
      value,
      placeholder,
      'aria-describedby': hint ? `${fieldId}-hint` : null,
      oninput: (event) => setDraft(id, { [name]: event.target.value }),
    }),
  );
}

const FormError = ({ id }) =>
  store.ui.errors[id]
    ? p({ class: 'field-message', role: 'alert' }, h(Icon, { name: 'alert', size: 16 }), span(null, store.ui.errors[id]))
    : null;

function TtsForm() {
  const draft = store.ui.drafts.tts;
  const { voices, styles, limits } = store.meta;
  return h(
    JobForm,
    {
      id: 'tts',
      action: '読み上げを作成',
      disabled: !draft.text.trim(),
      params: () => ({ text: draft.text, voice: draft.voice, style: draft.style }),
    },
    h(TextField, {
      service: 'tts',
      name: 'text',
      title: '本文',
      limit: limits.tts_text,
      rows: 5,
      required: true,
      placeholder: '例：本日はお越しいただき、ありがとうございます。',
    }),
    h(Choices, { name: 'tts-voice', title: '声質', options: voices, value: draft.voice, onchange: (voice) => setDraft('tts', { voice }) }),
    h(Choices, { name: 'tts-style', title: '話し方', options: styles, value: draft.style, onchange: (style) => setDraft('tts', { style }) }),
    h(FormError, { id: 'tts' }),
  );
}

function ImageForm() {
  const draft = store.ui.drafts.image;
  const { image_sizes: sizes, limits } = store.meta;
  const editing = draft.mode === 'edit';
  return h(
    JobForm,
    {
      id: 'image',
      action: editing ? '画像を編集' : '画像を生成',
      disabled: editing ? !draft.source || !draft.instruction.trim() : !draft.prompt.trim(),
      params: () =>
        editing
          ? { mode: 'edit', prompt: draft.instruction, source: fileInfo(draft.source) }
          : { mode: 'new', prompt: draft.prompt, size: draft.size },
    },
    h(Choices, {
      name: 'image-mode',
      title: '作り方',
      options: [
        { value: 'new', label: '新規生成' },
        { value: 'edit', label: '手元の画像を編集' },
      ],
      value: draft.mode,
      onchange: (mode) => setDraft('image', { mode }),
    }),
    editing
      ? div(
          { key: 'edit', class: 'form-part' },
          h(SourceFile, { id: 'image', title: '編集する画像', accept: 'image/*', preview: (file) => img({ src: file.url, alt: `編集する画像：${file.name}` }) }),
          h(TextField, {
            service: 'image',
            name: 'instruction',
            title: '編集の指示',
            limit: limits.image_prompt,
            rows: 4,
            required: true,
            placeholder: '例：空を夕焼けに変えてください。',
          }),
        )
      : div(
          { key: 'new', class: 'form-part' },
          h(TextField, {
            service: 'image',
            name: 'prompt',
            title: '作りたい画像の説明',
            limit: limits.image_prompt,
            rows: 5,
            required: true,
            placeholder: '例：湖のほとりの山並み。夕暮れ、水彩画のような色合い。',
          }),
          h(Choices, { name: 'image-size', title: '画像の形', options: sizes, value: draft.size, onchange: (size) => setDraft('image', { size }) }),
        ),
    h(FormError, { id: 'image' }),
  );
}

function MusicForm() {
  const draft = store.ui.drafts.music;
  const { limits } = store.meta;
  return h(
    JobForm,
    {
      id: 'music',
      action: '楽曲を作成',
      disabled: !draft.description.trim(),
      params: () => ({ description: draft.description, lyrics: draft.lyrics }),
    },
    h(TextField, {
      service: 'music',
      name: 'description',
      title: '曲の説明',
      limit: limits.music_description,
      rows: 3,
      required: true,
      placeholder: '例：朝の散歩に合う、明るくゆったりしたアコースティックギターの曲。',
    }),
    h(TextField, {
      service: 'music',
      name: 'lyrics',
      title: '歌詞',
      limit: limits.music_lyrics,
      rows: 7,
      hint: '空のままなら、歌のない曲として扱います。',
      placeholder: '1行に1フレーズずつ入力します。',
    }),
    h(FormError, { id: 'music' }),
  );
}

function ScoreForm() {
  const draft = store.ui.drafts.score;
  return h(
    JobForm,
    {
      id: 'score',
      action: '譜面にする',
      disabled: !draft.source,
      params: () => ({ source: fileInfo(draft.source) }),
    },
    h(SourceFile, {
      id: 'score',
      title: '採譜する音声ファイル',
      accept: 'audio/*,.wav,.mp3,.flac,.m4a,.ogg',
      preview: (file) => audio({ controls: true, src: file.url, 'aria-label': `選んだ音声：${file.name}` }),
    }),
    h(FormError, { id: 'score' }),
  );
}

function SourceFile({ id, title, accept, preview }) {
  const { source } = store.ui.drafts[id];
  return div(
    { class: 'source' },
    strong({ class: 'source-title' }, title),
    source
      ? div(
          { key: source.url, class: 'source-file' },
          preview(source),
          h(PickedFile, { file: source, onremove: () => setDraft(id, { source: null }) }),
        )
      : null,
    h(FilePicker, {
      id: `${id}-source`,
      title: source ? '別のファイルを選ぶ' : 'ファイルを選ぶ',
      accept,
      onpick: ([file]) => setDraft(id, { source: pickFile(file) }),
    }),
    h(PrivacyNote),
  );
}

const FORMS = { tts: TtsForm, image: ImageForm, music: MusicForm, score: ScoreForm };
