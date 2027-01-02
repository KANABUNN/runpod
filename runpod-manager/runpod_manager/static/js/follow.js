// 会話の一覧を、新しい返答に合わせて下へ送る。前のやり取りを読み返している間は、動かさない。

// 一番下からこれより離れた所まで戻したら、読み返しているとみなす（画素）
const NEAR = 80;

let box = null;
let size = '';
let top = 0;
let reading = false;

// 返答で伸びたときだけでなく、画面の大きさが変わったときも、すぐに合わせ直す
const resized = new ResizeObserver(() => followMessages());

// 動いた向きも見る。送った画像があとから表示されて伸びた分を、読み返しと取り違えないため
function noteScroll({ target }) {
  if (target !== box) return;
  const below = box.scrollHeight - box.scrollTop - box.clientHeight;
  if (below <= NEAR) reading = false;
  else if (box.scrollTop < top) reading = true;
  top = box.scrollTop;
}

/** 画面を書き換えるたびに呼ぶ。 */
export function followMessages() {
  const now = document.getElementById('messages');
  if (now !== box) {
    resized.disconnect();
    box = now;
    followAgain();
    if (!box) return;
    box.addEventListener('scroll', noteScroll, { passive: true });
    resized.observe(box);
  }
  const wanted = box ? `${box.scrollHeight}/${box.clientHeight}` : '';
  if (wanted === size) return;
  size = wanted;
  if (!reading) box.scrollTop = box.scrollHeight;
}

/** 質問を送ったとき。読み返していた所から、新しいやり取りへ移る。 */
export function followAgain() {
  reading = false;
  size = '';
}
