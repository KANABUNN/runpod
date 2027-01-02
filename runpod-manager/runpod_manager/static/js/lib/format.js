// 数値と時刻の表示。取得できない値は「不明」と書き、0には置き換えない。

export const UNKNOWN = '不明';
// 接続先から受け取れない値。実モデル用の画面で使う
export const NOT_READ = '未取得';

const integer = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 0 });
const oneDecimal = new Intl.NumberFormat('ja-JP', {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

export const count = (value) => integer.format(value);
export const decimal = (value) => oneDecimal.format(value);
export const gib = (mib) => oneDecimal.format(mib / 1024);
// 画像の上限の表記。サーバーの説明とそろえる
export const mebibytes = (size) => `${integer.format(size / 2 ** 20)} MiB`;

export function bytes(size) {
  if (size === null || size === undefined) return UNKNOWN;
  if (size < 1000) return `${integer.format(size)} バイト`;
  if (size < 1e6) return `${integer.format(size / 1e3)} KB`;
  if (size < 1e9) return `${oneDecimal.format(size / 1e6)} MB`;
  return `${oneDecimal.format(size / 1e9)} GB`;
}

const pad = (value) => String(value).padStart(2, '0');

// 1時間未満は「30分05秒」、それ以上は「1時間05分30秒」
export function duration(totalSeconds) {
  const total = Math.max(0, Math.floor(totalSeconds + 0.001));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = pad(total % 60);
  return hours ? `${hours}時間${pad(minutes)}分${seconds}秒` : `${minutes}分${seconds}秒`;
}

export function countdown(totalSeconds) {
  const total = Math.max(0, Math.ceil(totalSeconds));
  return `${Math.floor(total / 60)}:${pad(total % 60)}`;
}

export function clock(iso) {
  if (!iso) return UNKNOWN;
  const at = new Date(iso);
  return `${pad(at.getHours())}:${pad(at.getMinutes())}:${pad(at.getSeconds())}`;
}

export function dateTime(iso) {
  if (!iso) return '—';
  const at = new Date(iso);
  return `${at.getMonth() + 1}/${at.getDate()} ${clock(iso)}`;
}
