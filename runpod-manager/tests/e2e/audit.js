// 画面の見え方を機械的に調べる。問題がなければ空の配列を返す。

const TEXT_TAGS = 'button, a, input, textarea, label, summary';
const name = (el) =>
  `${el.tagName.toLowerCase()}.${[...el.classList].join('.')}「${(el.innerText ?? '').trim().slice(0, 24)}」`;

// 読み上げのためだけに残した文字。目には見えないので、見え方は調べない
function onlyForReading(el) {
  for (let at = el; at; at = at.parentElement) if (getComputedStyle(at).clipPath === 'inset(50%)') return true;
  return Boolean(el.closest('.skip'));
}

const shown = (el) =>
  el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && !onlyForReading(el);

// いま操作できる範囲。確認画面を開いている間は、その中だけを調べる
const scope = () => document.querySelector('dialog[open]') ?? document.body;

const ownText = (el) => [...el.childNodes].filter((node) => node.nodeType === 3 && node.data.trim());

/** 横のはみ出し、切れた文字、小さすぎる操作部品を探す。 */
function layout() {
  const found = [];
  const width = document.documentElement.clientWidth;
  const over = document.documentElement.scrollWidth - width;
  if (over > 0) found.push(`ページが横に${over}pxはみ出しています`);
  for (const el of scope().querySelectorAll('*')) {
    if (!shown(el)) continue;
    const texts = ownText(el);
    const control = el.matches(TEXT_TAGS);
    if (!texts.length && !control) continue;
    const boxes = control ? [el.getBoundingClientRect()] : [];
    for (const node of texts) {
      const range = document.createRange();
      range.selectNodeContents(node);
      boxes.push(...range.getClientRects());
    }
    // 自分と親のうち、はみ出した部分を隠すものの内側に収まっているか
    for (let parent = el; parent && parent !== document.documentElement; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (/auto|scroll/.test(style.overflowX) && parent.scrollWidth > parent.clientWidth + 1 && !parent.matches('pre'))
        found.push(`横に送らないと読めません：${name(parent)}`);
      if (!/hidden|clip/.test(style.overflowX)) continue;
      const frame = parent.getBoundingClientRect();
      if (boxes.some((box) => box.left < frame.left - 1 || box.right > frame.right + 1))
        found.push(`端が切れています：${name(el)}`);
    }
    if (boxes.some((box) => box.width && (box.left < -1 || box.right > width + 1)))
      found.push(`画面の外に出ています：${name(el)}`);
    if (el.matches('button, a.button, summary, .pill, .switch')) {
      const box = el.getBoundingClientRect();
      if (box.height < 24 || box.width < 24) found.push(`押す場所が小さすぎます：${name(el)}`);
    }
  }
  const dialog = document.querySelector('dialog[open]');
  if (dialog) {
    const box = dialog.getBoundingClientRect();
    if (box.top < 0 || box.bottom > innerHeight + 1) found.push('確認画面が上下にはみ出しています');
    for (const button of dialog.querySelectorAll('.dialog-actions button')) {
      const rect = button.getBoundingClientRect();
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      if (!button.contains(hit)) found.push(`確認画面のボタンが見えません：${name(button)}`);
    }
  }
  return [...new Set(found)];
}

const painter = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', {
  willReadFrequently: true,
});

function rgba(color) {
  painter.clearRect(0, 0, 1, 1);
  painter.fillStyle = color;
  painter.fillRect(0, 0, 1, 1);
  const [r, g, b, a] = painter.getImageData(0, 0, 1, 1).data;
  return [r, g, b, a / 255];
}

const over = (top, below) => [0, 1, 2].map((i) => top[i] * top[3] + below[i] * (1 - top[3]));

function luminance(color) {
  const [r, g, b] = color.map((value) => {
    const c = value / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// 部品の後ろに見えている色。しま模様なら、使っている色をすべて返す。
// 端に付けた目印（繰り返さないグラデーション）は、文字の後ろに来ないので数えない
function backdrops(el) {
  if (!el) return [[255, 255, 255]];
  const style = getComputedStyle(el);
  const fill = rgba(style.backgroundColor);
  const below = fill[3] === 1 ? [fill.slice(0, 3)] : backdrops(el.parentElement).map((b) => over(fill, b));
  const pattern = style.backgroundImage.startsWith('repeating-') ? style.backgroundImage : '';
  const stripes = (pattern.match(/(?:rgba?|color)\([^)]*\)/g) ?? []).map(rgba);
  return stripes.length ? stripes.flatMap((stripe) => below.map((b) => over(stripe, b))) : below;
}

function ratio(a, b) {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
}

const OFF = ':disabled, .file-picker-off, [aria-disabled=true]';

/** 文字と背景の明暗差が、WCAG 2.2のAA（4.5、大きな文字は3）に届かないものを探す。 */
function contrast() {
  const found = [];
  for (const el of scope().querySelectorAll('*')) {
    if (!shown(el) || !ownText(el).length || el.closest(OFF)) continue;
    // 無効な選択肢の文字も除く
    if (el.closest('label')?.querySelector('input:disabled')) continue;
    const style = getComputedStyle(el);
    const svg = el instanceof SVGElement;
    const color = rgba(svg ? style.fill : style.color);
    const worst = Math.min(...backdrops(el).map((below) => ratio(over(color, below), below)));
    const size = parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    if (worst < (large ? 3 : 4.5)) found.push(`${worst.toFixed(2)}：${svg ? el.textContent : name(el)}`);
  }
  return [...new Set(found)];
}

// 枠か塗りで、押せる場所や書ける場所だと分かる部品
const BOUNDED = [
  'input:is([type=text], [type=number])',
  'textarea',
  'select',
  '.pill > span',
  '.segments',
  '.segment input:checked + span',
  '.switch-track',
  '.step-button',
  '.button:not(.button-quiet)',
  '.chip',
  '.choice',
  '.guide-tabs button',
].join(', ');

/** 操作部の境界とアイコンの明暗差が、3に届かないものを探す。 */
function controls() {
  const found = [];
  const off = (el) => el.closest(OFF) || el.closest('label')?.querySelector('input:disabled');
  for (const el of scope().querySelectorAll(BOUNDED)) {
    if (!shown(el) || off(el)) continue;
    const style = getComputedStyle(el);
    const outside = backdrops(el.parentElement);
    const edges = [style.backgroundColor];
    if (parseFloat(style.borderTopWidth) && style.borderTopStyle !== 'none') edges.push(style.borderTopColor);
    // 枠か塗りの、はっきりしているほう
    const best = Math.max(
      ...edges.map(rgba).map((edge) => Math.min(...outside.map((below) => ratio(over(edge, below), below)))),
    );
    if (best < 3) found.push(`境界 ${best.toFixed(2)}：${name(el)}`);
  }
  for (const icon of scope().querySelectorAll('svg.icon')) {
    if (!shown(icon) || off(icon)) continue;
    const color = rgba(getComputedStyle(icon).stroke);
    const worst = Math.min(...backdrops(icon).map((below) => ratio(over(color, below), below)));
    if (worst < 3) found.push(`アイコン ${worst.toFixed(2)}：${name(icon.parentElement)}`);
  }
  return [...new Set(found)];
}
