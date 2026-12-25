// 各AIの入力項目の扱い。画面の部品は components/fields.js にある。
//
// 項目の名前・説明・範囲・初期値は、サーバーの core/forms.py から届く定義をそのまま使う。
// 確かめ方と誤りの文面は core/fields.py とそろえている。画面で防いだうえで、
// サーバーでも同じ条件で確かめる。

import { store, update } from './store.js';

// 画像だけは、新規生成と編集で入力を分ける。書きかけの内容が混ざらないようにするため
export const formOf = (service) => (service === 'image' ? `image_${store.ui.imageMode}` : service);
export const serviceOf = (formId) => store.meta.forms[formId].service;

const specsOf = (formId) => store.meta.forms[formId].fields;
const isBlank = (text) => !text.trim();
const count = (value) => value.toLocaleString('en-US');
// 絵文字なども1文字と数える（サーバーの数え方に合わせる）
export const lengthOf = (text) => [...text].length;

// 「項目名・原因・直し方」の順の説明
const explain = (spec, cause, remedy) => `「${spec.label}」${cause}${remedy}`;

// --- 数値 -------------------------------------------------------------

const NUMBER = /^([+-]?)(?=\.?\d)(\d*)(?:\.(\d*))?$/;

// 全角の数字、全角や数学用の記号、桁区切りも受け付ける
const plain = (text) =>
  text.normalize('NFKC').replaceAll('−', '-').replace(/(?<=\d),(?=\d{3}(?!\d))/g, '').trim();

const decimals = (value) => String(value).split('.')[1]?.length ?? 0;

// 0.1 のような小数を誤差なく比べられるように、小数点を外した整数にそろえる
function scaled(text, places) {
  const [, sign, whole, fraction = ''] = NUMBER.exec(text);
  return BigInt(`${sign === '-' ? '-' : ''}${whole}${fraction.padEnd(places, '0')}`);
}

function formatNumber(spec, value, { trim = false, grouped = spec.grouped } = {}) {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: trim ? 0 : spec.digits,
    maximumFractionDigits: spec.digits,
    useGrouping: grouped,
  });
}

// 入力欄に入れる表記。桁区切りは付けない
const inputText = (spec, value) => formatNumber(spec, value, { grouped: false });

function parseNumber(spec, raw) {
  const text = plain(raw);
  if (!text) {
    return { error: explain(spec, 'が空です。', `${spec.range_text}の数値を入力するか、初期値に戻してください。`) };
  }
  const match = NUMBER.exec(text);
  if (!match) return { error: explain(spec, 'を数値として読み取れません。', '半角の数字で入力してください。') };
  const value = Number(text) + 0;
  const shown = Math.abs(value) < 1e15 ? String(value) : '大きすぎる数値';
  if (value < spec.low || value > spec.high) {
    const cause = `は${spec.range_text}の範囲で指定します（いまの値：${shown}）。`;
    return { error: explain(spec, cause, '範囲内の数値に直してください。') };
  }
  const places = Math.max(spec.digits, match[3]?.length ?? 0, decimals(spec.low));
  const [number, low, step] = [text, String(spec.low), String(spec.step)].map((t) => scaled(t, places));
  const rest = (number - low) % step;
  if (rest) {
    const near = [number - rest, number - rest + step]
      .map((n) => Number(n) / 10 ** places)
      .filter((n) => n <= spec.high)
      .map((n) => formatNumber(spec, n, { trim: true }));
    const cause = `は${spec.step_text}指定します（いまの値：${shown}）。`;
    return { error: explain(spec, cause, `たとえば${near.join('か')}にしてください。`) };
  }
  return { value };
}

// 「−」「＋」や矢印キーで動かした次の値。きりのよい値へ動かし、範囲の端で止める
export function stepped(spec, raw, direction, width) {
  const text = plain(raw);
  const from = NUMBER.test(text) ? Number(text) : (spec.default ?? spec.start ?? spec.low);
  const ratio = from / width;
  const near = Math.round(ratio);
  const even = Math.abs(ratio - near) < 1e-6;
  const next = even ? near + direction : direction > 0 ? Math.ceil(ratio) : Math.floor(ratio);
  return inputText(spec, Math.min(spec.high, Math.max(spec.low, next * width)));
}

// --- 1つの項目の読み方 ------------------------------------------------

// 何も変えていないときの値
function initial(spec, values) {
  if (spec.follows) return spec.follow_values[values[spec.follows]];
  if (spec.kind === 'number') return spec.default;
  if (spec.kind === 'choice') return spec.default ?? spec.choices[0].value;
  if (spec.kind === 'file') return spec.many === 1 ? null : [];
  return '';
}

// 入力欄に入っているそのままの内容。数値の null は「自動」
function rawOf(form, spec, values) {
  if (spec.key === 'mode') return store.ui.imageMode;
  if (spec.key in form.values) return form.values[spec.key];
  const value = initial(spec, values);
  return spec.kind === 'number' && value !== null ? inputText(spec, value) : value;
}

const inUse = (spec, values) =>
  (!spec.when || values[spec.when.key] === spec.when.value) &&
  (!spec.yields_to || !values[spec.yields_to]);

function parse(spec, raw) {
  if (spec.kind === 'number' && raw !== null) return parseNumber(spec, raw);
  if (spec.kind !== 'text') return { value: raw };
  const length = lengthOf(raw);
  if (length <= spec.limit) return { value: isBlank(raw) ? '' : raw };
  const cause = `が長すぎます（いまは${count(length)}文字）。`;
  // 書いてあることに変わりはないので、中身は残したまま誤りにする
  return { value: raw, error: explain(spec, cause, `${count(spec.limit)}文字以内に短くしてください。`) };
}

// 必要なものが入っていないときの説明。ほかの項目で足りることもあるので、すべて読んだあとで確かめる
function missing(spec, value, values) {
  if (spec.kind === 'file' && value === null) return explain(spec, 'が選ばれていません。', spec.remedy);
  if (spec.kind !== 'text' || !spec.required || value) return null;
  if (spec.optional_with && values[spec.optional_with].length) return null;
  return explain(spec, 'が空です。', spec.remedy);
}

// 縦横の候補を持つ項目で、いまの幅と高さに当たる候補
const presetOf = (spec, { width, height }) =>
  Object.keys(spec.sizes).find((name) => spec.sizes[name][0] === width && spec.sizes[name][1] === height);

const hasSizes = (spec) => Object.keys(spec.sizes ?? {}).length > 0;

const labelOf = (spec, value) => spec.choices.find((choice) => choice.value === value).label;

// 画面に見せる値。自由に書いた文は、文字数だけにする
function show(spec, value, values) {
  if (spec.kind === 'text') return value ? `${count(lengthOf(value))}文字` : spec.empty;
  if (spec.kind === 'number') {
    return value === null ? `自動（${spec.auto}）` : `${formatNumber(spec, value)}${spec.unit}`;
  }
  if (spec.kind === 'choice') {
    const custom = hasSizes(spec) && !presetOf(spec, values);
    return custom ? `カスタム（${values.width} × ${values.height}）` : labelOf(spec, value);
  }
  if (spec.many === 1) return value.name;
  return value.length ? `${value.length}枚（${value.map((file) => file.name).join('、')}）` : 'なし';
}

// --- 1つの用途の入力全体 -----------------------------------------------

const depends = (spec) => Number(Boolean(spec.when || spec.yields_to || spec.follows));

/**
 * いまの入力を読み、項目ごとの状態をまとめて返す。
 * 簡易と詳細のどちらを開いていても、結果は同じになる。
 */
export function readForm(formId) {
  const specs = specsOf(formId);
  const form = store.ui.forms[formId];
  const values = {};
  const items = {};
  // どれを使うかを決める項目から先に読む
  for (const spec of [...specs].sort((a, b) => depends(a) - depends(b))) {
    const used = inUse(spec, values);
    const raw = rawOf(form, spec, values);
    const { value = null, error = null } = used ? parse(spec, raw) : {};
    values[spec.key] = value;
    items[spec.key] = { spec, used, raw, value, error, empty: false, custom: false };
  }
  for (const spec of specs.filter(hasSizes)) {
    // 幅と高さが別の候補と同じなら、その候補を選んだものとして扱う
    const name = presetOf(spec, values);
    if (name) values[spec.key] = items[spec.key].value = name;
    items[spec.key].custom = !name;
  }
  const list = specs.map((spec) => items[spec.key]);
  const active = list.filter((item) => item.used);
  for (const item of active) {
    const { spec, value } = item;
    if (!item.error) {
      item.error = missing(spec, value, values);
      item.empty = Boolean(item.error);
    }
    item.changed = spec.advanced && (Boolean(item.error && !item.empty) || value !== initial(spec, values));
  }
  return {
    id: formId,
    items,
    list,
    values,
    errors: active.filter((item) => item.error),
    changed: active.filter((item) => item.changed),
  };
}

/** サーバーへ送る形。使わない項目は含めない。ファイルは名前とサイズだけにする。 */
export function paramsOf(read) {
  const describe = ({ name, size }) => ({ name, size });
  const entry = ({ spec, value }) => {
    if (spec.kind !== 'file') return [spec.key, value];
    return [spec.key, spec.many === 1 ? describe(value) : value.map(describe)];
  };
  return Object.fromEntries(read.list.filter((item) => item.used).map(entry));
}

/** 「今回の設定」に並べる内容。受け付けた後の「この依頼の設定」と同じ表記になる。 */
export function linesOf(read) {
  const text = ({ spec, value, error, empty }) => {
    if (empty) return spec.kind === 'file' ? '未選択' : '未入力';
    if (error) return '入力の確認が必要';
    if (spec.kind === 'choice' && hasSizes(spec) && ['width', 'height'].some((key) => read.items[key].error)) {
      return 'カスタム（幅と高さの確認が必要）';
    }
    return show(spec, value, read.values);
  };
  return read.list
    .filter((item) => item.used)
    .map((item) => ({ key: item.spec.key, label: item.spec.label, text: text(item), changed: item.changed }));
}

// --- 入力の変更 -------------------------------------------------------

function clear(form, key) {
  delete form.values[key];
  delete form.checked[key];
}

// 幅と高さのように、ほかの項目の選択に合わせて決まる値を、合わせた状態に戻す
function clearFollowers(formId, form, key) {
  for (const spec of specsOf(formId)) if (spec.follows === key) clear(form, spec.key);
}

// 直った項目は、次に入力を終えるまで誤りを出さない。書いている途中の値で驚かせないため。
// すべて直ったら、次に実行するまで「直してください」とも出さない
function settle(formId, form) {
  form.refused = null;
  const { list, errors } = readForm(formId);
  for (const { spec, used, error } of list) if (used && !error) delete form.checked[spec.key];
  if (!errors.length) form.tried = false;
}

export function setValue(formId, key, raw) {
  update((s) => {
    // 新規生成と編集の切り替えは、どちらの入力にも手を付けない
    if (key === 'mode') {
      s.ui.imageMode = raw;
      return;
    }
    const form = s.ui.forms[formId];
    form.values[key] = raw;
    clearFollowers(formId, form, key);
    settle(formId, form);
  });
}

// 「自動」と「指定する」の切り替え。指定した数値は、自動にしている間も覚えておく
export function setAuto(formId, spec, auto) {
  const form = store.ui.forms[formId];
  const now = form.values[spec.key];
  if (auto && typeof now === 'string') form.typed[spec.key] = now;
  setValue(formId, spec.key, auto ? null : (form.typed[spec.key] ?? inputText(spec, spec.start)));
}

/** 1つの項目の入力を終えた。誤りがあれば、直るまで欄のすぐ下に出す。 */
export function markChecked(formId, key) {
  const { items, values } = readForm(formId);
  update((s) => {
    const form = s.ui.forms[formId];
    if (items[key].error) form.checked[key] = true;
    // 幅と高さを候補と同じ大きさにしたら、その候補を選び直したことにする
    for (const spec of specsOf(formId).filter(hasSizes)) {
      if (!presetOf(spec, values)) continue;
      form.values[spec.key] = values[spec.key];
      clearFollowers(formId, form, spec.key);
    }
  });
}

/** 1項目だけを初期値に戻す。 */
export function resetField(formId, key) {
  update((s) => {
    const form = s.ui.forms[formId];
    clear(form, key);
    delete form.typed[key];
    settle(formId, form);
  });
}

/** 詳細設定をまとめて初期値に戻す。本文、歌詞、画像の形、選んだファイルは変えない。 */
export function resetAdvanced(formId) {
  update((s) => {
    const form = s.ui.forms[formId];
    for (const spec of specsOf(formId)) {
      if (!spec.advanced || spec.kind === 'file') continue;
      clear(form, spec.key);
      delete form.typed[spec.key];
    }
    settle(formId, form);
  });
}

/**
 * 送り終えた文章や添付を空にする。詳細設定は、続けて使えるように残す。
 * `sent` は送ったときの内容。応答を待つ間に書き直したものは消さない。
 */
export function clearSent(formId, sent) {
  update((s) => {
    const form = s.ui.forms[formId];
    for (const { spec, raw } of sent.list) {
      if (!spec.advanced && form.values[spec.key] === raw) clear(form, spec.key);
    }
  });
}

// --- 画面の中での場所 -------------------------------------------------

/** 入力欄の名前。編集の指示だけは、新規生成の説明と別の欄だと分かるようにする。 */
export const domId = (formId, key) =>
  `${serviceOf(formId)}-${formId === 'image_edit' && key === 'prompt' ? 'instruction' : key}`;

export function setDetail(service, open) {
  update((s) => {
    s.ui.detail[service] = open;
  });
}

/** その項目の欄へ移動する。詳細だけにある項目なら、詳細を開いてから移動する。 */
export function goToField(formId, key) {
  if (specsOf(formId).find((spec) => spec.key === key)?.advanced) setDetail(serviceOf(formId), true);
  // 描画が終わってから移動する
  setTimeout(() => {
    const row = document.getElementById(`${domId(formId, key)}-row`);
    row?.scrollIntoView({ block: 'center' });
    const target =
      row?.querySelector('input:not([type="radio"]), textarea, select') ?? row?.querySelector('input:checked');
    target?.focus({ preventScroll: true });
  });
}
