// 選んでもらった保存先へ書き込み、書き終えたことまで確かめる。
//
// 通常のダウンロードでは、渡した後にどうなったかをページから知る方法がない。保存先を選んでもらえば、
// ファイルを閉じ終えたことを確かめられる。この機能がないブラウザーでは、ダウンロードに渡すしかない。

import { ApiError } from './api.js';

const REASONS = {
  QuotaExceededError: '保存先の空き容量が足りません。',
  NotFoundError: '保存先のフォルダーが見つかりません。',
};
const REFUSED = '保存先に書き込めませんでした。ほかのソフトで開いていないか、書き込めるフォルダーかを確かめてください。';

const extension = (name) => name.slice(name.lastIndexOf('.'));

/**
 * 保存先を選んでもらう。操作の直後でないとブラウザーが断るので、ボタンを押したら最初に呼ぶ。
 * 書き終えたことを確かめられる保存先がなければ、handle は null になる。
 */
export async function choosePlace(name) {
  try {
    const handle = await window.showSaveFilePicker({
      id: 'results',
      startIn: 'downloads',
      suggestedName: name,
      types: [{ description: '成果物', accept: { 'application/octet-stream': [extension(name)] } }],
    });
    return { handle };
  } catch (error) {
    // 利用者が選ばずに閉じた
    if (error.name === 'AbortError') return { cancelled: true };
    // 機能がない、または設定で許可されていない
    return { handle: null };
  }
}

/** 書き込んで閉じ、大きさが合うことまで確かめる。閉じ終えるまで、保存先には反映されない。 */
export async function writeTo(handle, blob) {
  let size;
  try {
    const writable = await handle.createWritable();
    try {
      await writable.write(blob);
      await writable.close();
    } catch (error) {
      await writable.abort().catch(() => {});
      throw error;
    }
    ({ size } = await handle.getFile());
  } catch (error) {
    throw new ApiError('WRITE', REASONS[error.name] ?? REFUSED);
  }
  if (size !== blob.size) throw new ApiError('WRITE', '保存先に、最後まで書き込めませんでした。');
}

/**
 * 保存先を選ぶと、ブラウザーはその時点で空のファイルを置く。書き込めなかったときに、
 * 保存できたものと見間違えないよう片付ける。中身があるファイルには触らない。
 */
export async function discardEmpty(handle) {
  try {
    const { size } = await handle.getFile();
    if (size === 0) await handle.remove();
  } catch {
    // 片付けられなくても、保存済みにはならない
  }
}
