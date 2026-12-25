// 状態から画面を組み立てる小さな描画部品。
//
// 変わった部分だけをDOMに反映するため、1秒ごとに更新しても入力中の文字、
// 日本語変換、フォーカス、再生中の音声が途切れない。
// h() と render() は Preact と同じ形なので、必要になれば置き換えられる。

const SVG = 'http://www.w3.org/2000/svg';
const TEXT = '#text';

// DOMのプロパティとして設定するもの（属性では現在値が変わらないため）
const PROPERTIES = new Set(['checked', 'disabled', 'multiple']);

export function h(type, props, ...children) {
  const attributes = props ?? {};
  const kids = distinct(normalize(children, ''));
  if (typeof type === 'function') return type({ ...attributes, children: kids });
  return { type, props: attributes, key: attributes.key, children: kids, el: null, slot: '' };
}

// 子要素に「何番目の、どのキーか」を表す名前を付ける。
// 条件によって出たり消えたりする要素の後ろで、入力欄が作り直されないようにするため。
function normalize(children, prefix) {
  const result = [];
  children.forEach((child, index) => {
    const slot = `${prefix}${index}`;
    if (Array.isArray(child)) {
      result.push(...normalizeList(child, `${slot}.`));
    } else if (child !== null && child !== undefined && typeof child !== 'boolean') {
      result.push(named(child, child.key === undefined ? slot : `${slot}:${child.key}`));
    }
  });
  return result;
}

function normalizeList(list, prefix) {
  const result = [];
  list.forEach((child, index) => {
    if (Array.isArray(child)) {
      result.push(...normalizeList(child, `${prefix}${index}.`));
    } else if (child !== null && child !== undefined && typeof child !== 'boolean') {
      // すでに名前がある要素（部品に渡された子要素）は、その名前を引き継ぐ
      result.push(named(child, `${prefix}${child.key ?? (child.slot ? `~${child.slot}` : index)}`));
    }
  });
  return result;
}

// 同じ名前が並ぶと、片方が画面に残り続ける。キーが重なっていても必ず区別する
function distinct(vnodes) {
  const seen = new Set();
  for (const vnode of vnodes) {
    const { slot } = vnode;
    for (let n = 2; seen.has(vnode.slot); n += 1) vnode.slot = `${slot}#${n}`;
    seen.add(vnode.slot);
  }
  return vnodes;
}

function named(child, slot) {
  if (typeof child === 'object') return { ...child, slot };
  return { type: TEXT, text: String(child), slot, el: null };
}

// div({ class: 'card' }, '本文') のように書くための短縮形。最初の引数は必ず属性（なければ null）
export const tags = new Proxy(
  {},
  { get: (_, tag) => (props, ...children) => h(tag, props, ...children) },
);

export function render(vnode, container) {
  const next = normalize([vnode], '');
  patchChildren(container, container.__vnodes ?? [], next, false);
  container.__vnodes = next;
}

function create(vnode, inSvg) {
  if (vnode.type === TEXT) {
    vnode.el = document.createTextNode(vnode.text);
    return vnode.el;
  }
  const svg = inSvg || vnode.type === 'svg';
  const el = svg ? document.createElementNS(SVG, vnode.type) : document.createElement(vnode.type);
  vnode.el = el;
  const { value, ...rest } = vnode.props;
  for (const [name, content] of Object.entries(rest)) setProp(el, name, undefined, content);
  for (const child of vnode.children) el.append(create(child, svg));
  // 選択欄の値は、選択肢ができてから設定する
  if (value !== undefined) el.value = value;
  return el;
}

function patch(before, after, inSvg) {
  const el = (after.el = before.el);
  if (after.type === TEXT) {
    if (before.text !== after.text) el.data = after.text;
    return;
  }
  const svg = inSvg || after.type === 'svg';
  const names = new Set([...Object.keys(before.props), ...Object.keys(after.props)]);
  names.delete('value');
  for (const name of names) setProp(el, name, before.props[name], after.props[name]);
  patchChildren(el, before.children, after.children, svg);
  const { value } = after.props;
  if (value !== undefined && el.value !== String(value)) el.value = value;
}

function patchChildren(parent, before, after, svg) {
  const reusable = new Map(before.map((vnode) => [vnode.slot, vnode]));
  const pending = [];
  for (const vnode of after) {
    const old = reusable.get(vnode.slot);
    if (old && old.type === vnode.type) {
      reusable.delete(vnode.slot);
      patch(old, vnode, svg);
    } else {
      create(vnode, svg);
      pending.push(vnode);
    }
  }
  for (const vnode of reusable.values()) remove(vnode);
  let cursor = parent.firstChild;
  for (const vnode of after) {
    if (vnode.el === cursor) cursor = cursor.nextSibling;
    else parent.insertBefore(vnode.el, cursor);
  }
  for (const vnode of pending) mounted(vnode);
}

function mounted(vnode) {
  if (vnode.type === TEXT) return;
  vnode.children.forEach(mounted);
  vnode.props.onmount?.(vnode.el);
}

function remove(vnode) {
  unmounted(vnode);
  vnode.el.remove();
}

function unmounted(vnode) {
  if (vnode.type === TEXT) return;
  vnode.props.onunmount?.(vnode.el);
  vnode.children.forEach(unmounted);
}

function setProp(el, name, before, after) {
  if (name === 'key' || name === 'onmount' || name === 'onunmount') return;
  if (PROPERTIES.has(name)) {
    // 利用者の操作で変わっていることがあるため、前回の指定ではなく今の値と比べる
    if (el[name] !== Boolean(after)) el[name] = Boolean(after);
  } else if (before === after) {
    return;
  } else if (name === 'style') {
    setStyle(el, before ?? {}, after ?? {});
  } else if (name.startsWith('on')) {
    listen(el, name.slice(2), after);
  } else if (after === null || after === undefined || after === false) {
    el.removeAttribute(name);
  } else {
    el.setAttribute(name, after === true ? '' : after);
  }
}

// style属性は安全のためのヘッダー（CSP）で禁止しているので、プロパティ経由で設定する
function setStyle(el, before, after) {
  for (const name of Object.keys(before)) if (!(name in after)) el.style.removeProperty(name);
  for (const [name, value] of Object.entries(after)) {
    if (before[name] !== value) el.style.setProperty(name, value);
  }
}

function listen(el, event, handler) {
  el.__handlers ??= {};
  if (!(event in el.__handlers)) {
    el.addEventListener(event, (e) => el.__handlers[event]?.(e));
  }
  el.__handlers[event] = handler;
}
