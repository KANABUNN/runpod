// 押した人が、どの表示を見て選んだのかを決める。
//
// 一覧は、利用者の操作とは関係なく新しくなる。押す直前に変わることも、マウスのボタンを押してから
// 離すまでの間に変わることもある（押したことを知らせる通信の応答でも、一覧は新しくなる）。
// そのまま送ると、まだ見ていない内容について選んだことになる。

// 表示が変わったことに気付くまでの時間。これより早く押されたものは、変わる前の表示への選択とみなす
const NOTICE_MS = 1000;

const shown = new Map(); // 部品ごとの、いま表している選択、それを表し始めた時刻、その前の選択

/**
 * 部品がいま表している選択を覚える。描画のたびに呼ぶ。
 * 返す関数を押されたときに呼ぶと、押した人が見ていた選択が分かる。
 */
export function remember(key, choice) {
  const last = shown.get(key);
  if (!last || JSON.stringify(last.choice) !== JSON.stringify(choice)) {
    const now = performance.now();
    // 続けて変わったときは、最後に落ち着いて見られたものを残す
    const settled = !last || now - last.since >= NOTICE_MS || last.before === undefined;
    shown.set(key, { choice, since: now, before: settled ? last?.choice : last.before });
  }
  return () => {
    const { since, before } = shown.get(key) ?? {};
    return before !== undefined && performance.now() - since < NOTICE_MS ? before : choice;
  };
}

/** 部品が画面から消えたときに呼ぶ。次に出たときは、初めて見せるものとして扱う。 */
export const forget = (key) => shown.delete(key);
