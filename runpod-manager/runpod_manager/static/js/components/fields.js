// 各AIの入力項目の表示。
//
// 簡易では名前と入力欄だけを、詳細では説明・範囲・増減の傾向・選択肢の違いも常に見せる。
// 表示する文はすべて、サーバーから届く定義（core/forms.py）にある。

import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { Button, Note } from './ui.js';
import { FilePicker, PickedFile, PrivacyNote } from './inputs.js';
import { pickFile, toast } from '../actions.js';
import {
  domId,
  goToField,
  lengthOf,
  linesOf,
  markChecked,
  resetAdvanced,
  resetField,
  serviceOf,
  setAuto,
  setDetail,
  setValue,
  stepped,
} from '../forms.js';
import { live, store } from '../store.js';

const {
  audio, button, dd, details, div, dl, dt, fieldset, h3, img, input, label, legend, li, option, p, section, select,
  span, strong, summary, textarea, ul,
} = tags;

// 切れている間は、ほかのボタンと同じように押せなくする
const offline = () => !store.online;

// --- 簡易と詳細の切り替え -----------------------------------------------

export function ViewSwitch({ service }) {
  const open = store.ui.detail[service];
  const segment = (value, text, chosen) =>
    label(
      { class: 'segment' },
      input({
        type: 'radio',
        name: `${service}-view`,
        value,
        checked: chosen,
        onchange: () => setDetail(service, value === 'detail'),
      }),
      span(null, text),
    );
  return fieldset(
    { class: 'segments view-switch' },
    legend({ class: 'visually-hidden' }, '入力画面の表示'),
    segment('simple', '簡易', !open),
    segment('detail', '詳細', open),
  );
}

// --- 1つの項目 --------------------------------------------------------

// 文章の欄の、はじめの行数
const ROWS = {
  'chat-message': 3,
  'tts-text': 5,
  'image-prompt': 5,
  'image-instruction': 4,
  'music-description': 3,
  'music-lyrics': 7,
  'chat-system': 3,
};

// 選択肢がこれより多いときは、一覧から選ぶ形にする
const MANY = 8;

/** 項目の名前、説明、入力欄、誤りの説明を1まとまりにして表示する。 */
export function Item({ key, read, item, detail, ...extra }) {
  const { spec } = item;
  const id = domId(read.id, spec.key);
  const parts = { text: TextControl, number: NumberControl, choice: ChoiceControl, file: FileControl };
  const error = errorOf(read, item);
  // 空のままでもよい項目は、空のときの扱いを簡易でも示す
  const summaryShown = detail || (spec.kind === 'text' && !spec.required);
  const help = [
    summaryShown ? `${id}-summary` : null,
    detail && spec.kind === 'text' ? `${id}-example` : null,
    spec.kind === 'number' ? `${id}-range ${id}-trend` : null,
    extra.hint ? `${id}-hint` : null,
    error ? `${id}-error` : null,
  ];
  return div(
    { key, id: `${id}-row`, class: `item item-${spec.kind}${error ? ' item-error' : ''}${item.used ? '' : ' item-unused'}` },
    h(ItemHead, { id, read, item }),
    summaryShown ? p({ class: 'item-summary', id: `${id}-summary` }, spec.summary) : null,
    item.used ? null : h(UnusedNote, { read, spec }),
    h(parts[spec.kind], {
      id,
      read,
      item,
      detail,
      invalid: error ? 'true' : null,
      help: help.filter(Boolean).join(' ') || null,
      ...extra,
    }),
    detail && spec.kind === 'text' ? p({ class: 'item-example', id: `${id}-example` }, `入力例：${spec.example}`) : null,
    extra.hint ? p({ class: 'field-hint', id: `${id}-hint` }, extra.hint) : null,
    error
      ? p({ class: 'field-message', id: `${id}-error` }, h(Icon, { name: 'alert', size: 16 }), span(null, error))
      : null,
    detail ? h(More, { spec }) : null,
  );
}

// 誤りを欄のすぐ下に出すか。入力の途中では出さず、入力を終えてから知らせる
function errorOf(read, { spec, error, empty }) {
  const form = store.ui.forms[read.id];
  if (form.refused?.key === spec.key) return form.refused.message;
  return error && (form.tried || (form.checked[spec.key] && !empty)) ? error : null;
}

function ItemHead({ id, read, item }) {
  const { spec, raw } = item;
  // 1つの入力欄に対応する項目だけ、名前を押すとその欄へ移るようにする
  const single = spec.kind === 'text' || (spec.kind === 'number' && raw !== null) || isList(spec);
  const title = `${spec.label}${spec.kind === 'text' && !spec.required ? '（なくても可）' : ''}`;
  // 選んだファイルは、下にある「選択をやめる」で外す
  const resettable = item.changed && spec.kind !== 'file';
  return div(
    { class: 'item-head' },
    single
      ? label({ class: 'item-name', id: `${id}-name`, for: id }, title)
      : span({ class: 'item-name', id: `${id}-name` }, title),
    item.changed ? span({ class: 'tag tag-changed' }, '変更中') : null,
    spec.kind === 'text'
      ? span({ class: 'field-counter' }, `${lengthOf(raw)} / ${spec.limit}`)
      : null,
    resettable
      ? h(
          Button,
          {
            variant: 'quiet',
            icon: 'undo',
            disabled: offline(),
            'aria-label': `「${spec.label}」を初期値に戻す`,
            onclick: () => {
              resetField(read.id, spec.key);
              goToField(read.id, spec.key);
            },
            'data-act': `reset-${id}`,
          },
          '初期値に戻す',
        )
      : null,
  );
}

// ほかの項目を優先しているため、いまは使わない候補の説明
function UnusedNote({ read, spec }) {
  const key = spec.when?.key ?? spec.yields_to;
  const other = read.items[key];
  const reason = spec.when
    ? `「${other.spec.label}」で「${other.spec.choices.find((c) => c.value === other.raw).label}」を選んでいるため、ここの候補は使いません。`
    : `「${other.spec.label}」に書いた内容を使うため、ここの候補は使いません。`;
  return div(
    { class: 'item-reason' },
    p(null, reason),
    h(Button, { variant: 'quiet', disabled: offline(), onclick: () => goToField(read.id, key) }, `「${other.spec.label}」を開く`),
  );
}

// 押すと開く、くわしい説明。元の名前と、範囲や初期値の根拠もここに書く
export function More({ spec }) {
  return details(
    { class: 'more' },
    summary(null, '詳細説明', span({ class: 'visually-hidden' }, `（${spec.label}）`)),
    div(
      { class: 'more-body' },
      p(null, spec.detail),
      dl(
        null,
        spec.original ? div(null, dt(null, '元の名前'), dd({ translate: 'no' }, spec.original)) : null,
        spec.basis ? div(null, dt(null, '決めた根拠'), dd(null, spec.basis)) : null,
      ),
    ),
  );
}

// --- 文章 -------------------------------------------------------------

function TextControl({ id, read, item, detail, invalid, help, onkeydown }) {
  const { spec, raw } = item;
  return textarea({
    id,
    rows: ROWS[id] ?? 2,
    value: raw,
    placeholder: detail ? null : `例：${spec.example}`,
    'aria-describedby': help,
    'aria-invalid': invalid,
    oninput: (event) => setValue(read.id, spec.key, event.target.value),
    onchange: () => markChecked(read.id, spec.key),
    onkeydown,
  });
}

// --- 数値 -------------------------------------------------------------

function NumberControl({ id, read, item, invalid, help }) {
  const { spec, raw } = item;
  const automatic = raw === null;
  const move = (direction, width) => {
    setValue(read.id, spec.key, stepped(spec, raw, direction, width));
    markChecked(read.id, spec.key);
  };
  return [
    div(
      { class: 'item-control' },
      spec.auto
        ? div(
            { class: 'segments', role: 'radiogroup', 'aria-labelledby': `${id}-name`, 'aria-describedby': help },
            [
              ['auto', '自動', automatic],
              ['fixed', '指定する', !automatic],
            ].map(([value, text, chosen]) =>
              label(
                { key: value, class: 'segment' },
                input({
                  type: 'radio',
                  name: `${id}-auto`,
                  value,
                  checked: chosen,
                  onchange: () => setAuto(read.id, spec, value === 'auto'),
                }),
                span(null, text),
              ),
            ),
          )
        : null,
      automatic
        ? p({ class: 'item-auto' }, `自動（${spec.auto}）`)
        : div(
            { class: `stepper${spec.trend ? ' stepper-wide' : ''}` },
            spec.trend ? null : h(StepButton, { spec, id, sign: -1, onclick: () => move(-1, spec.nudge) }),
            input({
              id,
              type: 'text',
              inputmode: spec.digits ? 'decimal' : 'numeric',
              autocomplete: 'off',
              value: raw,
              'aria-describedby': help,
              'aria-invalid': invalid,
              oninput: (event) => setValue(read.id, spec.key, event.target.value),
              onchange: () => markChecked(read.id, spec.key),
              onkeydown: (event) => {
                if (event.isComposing) return;
                if (event.key === 'Enter') markChecked(read.id, spec.key);
                const direction = { ArrowUp: 1, ArrowDown: -1 }[event.key];
                if (!direction || spec.trend) return;
                event.preventDefault();
                move(direction, spec.step);
              },
            }),
            spec.trend ? null : h(StepButton, { spec, id, sign: 1, onclick: () => move(1, spec.nudge) }),
            spec.unit ? span({ class: 'item-unit' }, spec.unit.trim()) : null,
          ),
      p(
        { class: 'item-range', id: `${id}-range` },
        span(null, `範囲：${spec.range_text}${spec.unit}（${spec.step_text.slice(0, -1)}）`),
        span(null, `初期値：${defaultText(spec, read)}`),
      ),
    ),
    ul(
      { class: 'item-trend', id: `${id}-trend` },
      spec.trend
        ? li(null, h(Icon, { name: 'info', size: 16 }), span(null, spec.trend))
        : [
            li({ key: 'up' }, h(Icon, { name: 'up', size: 16 }), span(null, strong(null, '大きくすると'), spec.up)),
            li({ key: 'down' }, h(Icon, { name: 'down', size: 16 }), span(null, strong(null, '小さくすると'), spec.down)),
          ],
    ),
  ];
}

function defaultText(spec, read) {
  if (spec.follows) return `「${read.items[spec.follows].spec.label}」に合わせる`;
  if (spec.default === null) return `自動（${spec.auto}）`;
  return `${spec.default.toLocaleString('en-US', { minimumFractionDigits: spec.digits })}${spec.unit}`;
}

function StepButton({ spec, id, sign, onclick }) {
  const up = sign > 0;
  return button(
    {
      type: 'button',
      class: 'step-button',
      disabled: offline(),
      'aria-label': `「${spec.label}」を${up ? '大きく' : '小さく'}する`,
      'aria-controls': id,
      onclick,
    },
    h(Icon, { name: up ? 'plus' : 'minus', size: 18 }),
  );
}

// --- 選択 -------------------------------------------------------------

const isList = (spec) => spec.kind === 'choice' && spec.choices.length > MANY;

function ChoiceControl({ id, read, item, detail, invalid, help }) {
  const { spec, used, value, raw, custom } = item;
  const current = value ?? raw;
  const choose = (next) => setValue(read.id, spec.key, next);
  if (isList(spec)) {
    return [
      select(
        { id, value: current, 'aria-describedby': `${help ?? ''} ${id}-note`.trim(), onchange: (event) => choose(event.target.value) },
        spec.choices.map((choice) => option({ key: choice.value, value: choice.value }, choice.label)),
      ),
      p({ class: 'item-note', id: `${id}-note` }, spec.choices.find((choice) => choice.value === current).note),
    ];
  }
  const pill = ({ value: name, label: text, note }, chosen) =>
    label(
      { key: name, class: 'pill' },
      input({
        type: 'radio',
        name: id,
        value: name,
        checked: chosen,
        disabled: !used,
        onchange: () => (name === 'custom-size' ? null : choose(name)),
      }),
      span(null, span({ class: 'pill-label' }, text), detail && note ? span({ class: 'pill-note' }, note) : null),
    );
  return div(
    {
      class: `pill-row${detail ? ' pill-cards' : ''}`,
      role: 'radiogroup',
      'aria-labelledby': `${id}-name`,
      'aria-describedby': help,
      'aria-invalid': invalid,
    },
    spec.choices.map((choice) => pill(choice, choice.value === current && !custom)),
    custom ? pill({ value: 'custom-size', label: customLabel(read), note: '幅か高さを変えたときの大きさです。' }, true) : null,
  );
}

function customLabel(read) {
  const { width, height } = read.values;
  return width && height ? `カスタム（${width} × ${height}）` : 'カスタム（幅と高さを確認）';
}

// --- ファイル ----------------------------------------------------------

function FileControl({ id, read, item, help }) {
  const { spec, raw } = item;
  return div(
    { class: 'source' },
    raw
      ? div(
          { key: raw.url, class: 'source-file' },
          spec.accept.startsWith('image')
            ? img({ src: raw.url, alt: `${spec.label}：${raw.name}` })
            : audio({ controls: true, src: raw.url, 'aria-label': `${spec.label}：${raw.name}` }),
          h(PickedFile, { file: raw, onremove: () => resetField(read.id, spec.key) }),
        )
      : null,
    h(FilePicker, {
      id,
      name: `${id}-name`,
      description: help,
      title: raw ? '別のファイルを選ぶ' : 'ファイルを選ぶ',
      accept: spec.accept,
      onpick: ([file]) => setValue(read.id, spec.key, pickFile(file)),
    }),
    h(PrivacyNote),
  );
}

// --- 詳細設定のまとまり --------------------------------------------------

const advanced = (read) => read.list.filter((item) => item.spec.advanced && item.used);

const ChangedCount = ({ count }) =>
  span({ class: `tag${count ? ' tag-changed' : ''}` }, count ? `${count}件変更中` : 'すべて初期値');

function ResetAll({ read, variant = 'plain' }) {
  const service = serviceOf(read.id);
  return h(
    Button,
    {
      variant,
      icon: 'undo',
      disabled: offline() || !read.changed.length,
      onclick: () => {
        resetAdvanced(read.id);
        toast('success', '詳細設定を初期値に戻しました。簡易にもある入力欄と、選んだファイルはそのままです。');
        // 押したボタンは使えなくなるので、選んでいる場所を近くへ移す
        const near =
          document.getElementById(`${service}-detail-title`) ??
          document.querySelector(`input[name="${service}-view"]:checked`);
        near?.focus({ preventScroll: true });
      },
      'data-act': `reset-all-${service}`,
    },
    '詳細設定を初期値に戻す',
  );
}

const DETAIL_LEAD = live
  ? '標準のままでも使えます。変えたい項目だけ直してください。変えた値は、次に送る質問から使います。'
  : '標準のままでも使えます。変えたい項目だけ直してください。この試作版では、設定を変えても見本の結果は変わりません。実機での効き方は、接続する前に確認します。';

/** 詳細だけにある項目。会話では右側の囲みに、ほかの用途では入力欄の続きに置く。 */
export function DetailFields({ read }) {
  return section(
    { class: 'detail', 'aria-labelledby': `${serviceOf(read.id)}-detail-title` },
    div(
      { class: 'detail-head' },
      h3({ id: `${serviceOf(read.id)}-detail-title`, tabindex: '-1' }, h(Icon, { name: 'sliders' }), span(null, '詳細設定')),
      h(ChangedCount, { count: read.changed.length }),
      h(ResetAll, { read }),
    ),
    h(Note, null, DETAIL_LEAD),
    advanced(read).map((item) => h(Item, { key: `${read.id}-${item.spec.key}`, read, item, detail: true })),
  );
}

/** 簡易に戻しても、詳細で変えた値は使う。見えないまま実行しないように、件数と確認の手段を出す。 */
export function HiddenSettings({ read }) {
  const hidden = read.errors.filter((item) => item.spec.advanced);
  const { changed } = read;
  if (!hidden.length && !changed.length) return null;
  const wrong = hidden.length > 0;
  const names = (wrong ? hidden : changed).map((item) => `「${item.spec.label}」`).join('');
  return div(
    { class: `hidden-settings${wrong ? ' hidden-settings-wrong' : ''}` },
    h(Icon, { name: wrong ? 'alert' : 'sliders', size: 20 }),
    div(
      { class: 'hidden-text' },
      strong(null, wrong ? `詳細設定に、直す項目が${hidden.length}件あります` : `詳細設定を${changed.length}件変更中`),
      p(null, wrong ? hidden[0].error : `${names}の変更した値を使って実行します。`),
    ),
    div(
      { class: 'button-row' },
      h(
        Button,
        {
          variant: 'small',
          disabled: offline(),
          onclick: () => goToField(read.id, (wrong ? hidden : changed)[0].spec.key),
          'data-act': `open-detail-${serviceOf(read.id)}`,
        },
        wrong ? '直す項目を開く' : '変更した項目を確認',
      ),
      h(ResetAll, { read, variant: 'small' }),
    ),
  );
}

/** 数値を決めたり候補を選んだりするつもりのEnterで、処理が始まらないようにする。 */
export function ignoreEnter(event) {
  if (event.key === 'Enter' && event.target.matches('input:is([type="radio"], [type="text"])')) event.preventDefault();
}

/** 実行できなかった理由。どこを直せばよいかを並べ、その欄へ移動できるようにする。 */
export function Problems({ read }) {
  const { tried, refused } = store.ui.forms[read.id];
  const errors = tried ? read.errors : [];
  if (!errors.length && !refused) return null;
  return div(
    { class: 'problems', role: 'alert' },
    strong(
      null,
      h(Icon, { name: 'alert', size: 20 }),
      span(null, refused ? '受け付けられませんでした' : `まだ実行していません。${errors.length}件を直してください`),
    ),
    refused ? p(null, refused.message) : null,
    ul(
      null,
      errors.map((item) =>
        li(
          { key: item.spec.key },
          span(null, item.error),
          h(
            Button,
            { variant: 'quiet', disabled: offline(), onclick: () => goToField(read.id, item.spec.key) },
            `「${item.spec.label}」へ移動`,
          ),
        ),
      ),
    ),
  );
}

// --- 使う設定の一覧 -----------------------------------------------------

export function SettingList({ lines }) {
  return dl(
    { class: 'setting-list' },
    lines.map((line) =>
      div(
        { key: line.key, class: line.changed ? 'setting-changed' : null },
        dt(null, line.label),
        dd(null, span(null, line.text), line.changed ? span({ class: 'tag tag-changed' }, '変更') : null),
      ),
    ),
  );
}

/** 実行する前に、使われる値をまとめて確かめるための一覧。文章は文字数だけを出す。 */
export function RunSettings({ read }) {
  return details(
    { class: 'run-settings' },
    summary(null, '今回の設定を確認'),
    h(SettingList, { lines: linesOf(read) }),
  );
}
