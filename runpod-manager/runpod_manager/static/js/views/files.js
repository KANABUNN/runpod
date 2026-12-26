import { h, tags } from '../lib/vdom.js';
import { Icon } from '../components/icons.js';
import { Button, Card, Empty, Meter, Note } from '../components/ui.js';
import { EvacuationBadge, SaveButton, transferOf } from '../components/results.js';
import { FilePicker, PrivacyNote } from '../components/inputs.js';
import { isPending, registerFiles, run, saveFiles, toast } from '../actions.js';
import { forget, remember } from '../seen.js';
import { isKnown, service, store, update } from '../store.js';
import { UNKNOWN, bytes, dateTime, decimal } from '../lib/format.js';

const { div, h1, h3, input, li, p, span, strong, table, tbody, td, th, thead, tr, ul } = tags;

const KINDS = {
  output: '成果物',
  conversation: '会話履歴',
  input: '入力ファイル',
  model: 'モデル',
  setup: '復元用',
};

export function FilesView() {
  const { files } = store.server;
  return div(
    { class: 'view' },
    h1({ tabindex: '-1' }, 'ファイル'),
    h(StorageSummary),
    h(TempArea, { files: files.filter((file) => file.area === 'temp').reverse() }),
    h(PersistentArea, { files: files.filter((file) => file.area === 'persistent') }),
  );
}

// 一時ディスクの空きと、保管料の無料枠は別の話なので、別の項目として並べる
function StorageSummary() {
  const { storage, pod } = store.server;
  const stopped = pod.state === 'stopped';
  const used = storage.temp_free_gb === null ? null : storage.temp_total_gb - storage.temp_free_gb;
  const amount = (value) => (value === null ? UNKNOWN : `${decimal(value)} GB`);
  return ul(
    { class: 'storage' },
    li(
      { class: 'card' },
      h3(null, '一時ディスクの空き'),
      p({ class: 'storage-value' }, strong(null, stopped ? '—' : amount(storage.temp_free_gb)), span(null, `/ ${storage.temp_total_gb} GB`)),
      used === null
        ? null
        : h(Meter, { value: used, max: storage.temp_total_gb, name: '一時ディスクの使用量', text: `${decimal(used)} GB使用中` }),
      p({ class: 'card-text' }, stopped ? 'Podの停止で消去されました。' : 'Podを停止すると、中のファイルはすべて消えます。'),
    ),
    li(
      { class: 'card' },
      h3(null, 'Global Volumeの使用量'),
      p({ class: 'storage-value' }, strong(null, isKnown() ? amount(storage.volume_used_gb) : UNKNOWN)),
      p({ class: 'card-text' }, span({ translate: 'no' }, `${storage.volume_name}（${storage.volume_mount}）`)),
      p({ class: 'card-text' }, 'Podを停止しても残ります。保管料は稼働料金とは別です。'),
    ),
    li(
      { class: 'card' },
      h3(null, '保管料の無料枠の残り'),
      p({ class: 'storage-value' }, strong(null, amount(storage.free_quota_left_gb)), span(null, `/ ${storage.free_quota_gb} GB`)),
      p(
        { class: 'card-text' },
        storage.free_quota_left_gb === null
          ? 'アカウント全体の合計使用量を取得できないため、計算していません。'
          : `アカウント全体で ${decimal(storage.account_used_gb)} GB 使用中です。`,
      ),
      p({ class: 'card-text' }, '無料枠は、このボリュームだけでなくアカウント全体で共有します。'),
    ),
  );
}

const savable = (file) => file.kind === 'output' || file.kind === 'conversation';

function TempArea({ files }) {
  const { selected } = store.ui;
  const outputs = files.filter(savable);
  const chosen = outputs.filter((file) => selected.has(file.id)).map((file) => file.id);
  const unsaved = outputs.filter((file) => file.evacuation === 'unsaved').map((file) => file.id);
  const locked = !isKnown() || Boolean(store.server.pod.blocked_reason);
  // 転送中のものは重ねて保存できない。保存先を選んだ後に断らないよう、先に押せなくしておく
  const moving = (ids) => outputs.some((file) => ids.includes(file.id) && transferOf(file));
  const toggle = (ids, on) =>
    update((s) => ids.forEach((id) => (on ? s.ui.selected.add(id) : s.ui.selected.delete(id))));
  return h(
    Card,
    {
      id: 'temp-title',
      icon: 'clock',
      title: '一時領域',
      aside: span({ class: 'tag tag-warn' }, 'Podの停止で消えます'),
    },
    div(
      { class: 'toolbar' },
      h(FilePicker, {
        id: 'pick-files',
        title: '手元のファイルを選ぶ',
        multiple: true,
        disabled: locked,
        onpick: registerFiles,
      }),
      h(
        Button,
        {
          icon: 'save',
          disabled: locked || !chosen.length || moving(chosen),
          busy: isPending(`save:${chosen.join(',')}`),
          onclick: () => saveFiles(chosen),
          'data-act': 'save-selected',
        },
        chosen.length > 1 ? `選んだ${chosen.length}件を保存（ZIP）` : '選んだものを保存',
      ),
      h(
        Button,
        {
          icon: 'save',
          disabled: locked || !unsaved.length || moving(unsaved),
          busy: isPending(`save:${unsaved.join(',')}`),
          onclick: () => saveFiles(unsaved),
          'data-act': 'save-unsaved',
        },
        `未保存をすべて保存（${unsaved.length}件）`,
      ),
    ),
    h(PrivacyNote),
    files.some((file) => file.evacuation === 'unconfirmed')
      ? h(
          Note,
          { icon: 'question', tone: 'warn' },
          '「保存未確認」は、ブラウザーへ渡したものの、書き終えたことを確かめられなかったファイルです。',
          '保存先で中身を確かめ、残っていれば「保存不要にする」を選んでください。それまでは未保存と同じように、自動停止を保留します。',
        )
      : null,
    files.length
      ? h(FileTable, {
          caption: '一時領域のファイル',
          files,
          selection: outputs.length
            ? {
                all: chosen.length === outputs.length,
                toggleAll: (on) => toggle(outputs.map((file) => file.id), on),
                has: (file) => selected.has(file.id),
                toggle: (file, on) => toggle([file.id], on),
              }
            : null,
          locked,
        })
      : h(
          Empty,
          null,
          store.server.pod.state === 'stopped'
            ? 'Podの停止により、一時領域は消去されました。'
            : 'まだファイルはありません。AIで作ったものや、選んだファイルがここに並びます。',
        ),
  );
}

function PersistentArea({ files }) {
  return h(
    Card,
    {
      id: 'persistent-title',
      icon: 'lock',
      title: '永続領域',
      aside: span({ class: 'tag tag-ok' }, 'Podを停止しても残ります'),
    },
    h(Note, null, '保存先の構成を示すデモの一覧です。実際のファイルはなく、サイズは概算です。'),
    h(FileTable, { caption: '永続領域のファイル', files }),
  );
}

function FileTable({ caption, files, selection, locked }) {
  // 新しいファイルができると行がずれる。その直後に押すと、隣の行や、まだ見ていない行に当たる
  const rows = files.map((file) => file.id).join(',');
  const seen = remember(caption, rows);
  const shifted = () => seen() !== rows;
  return div(
    { class: 'table-wrap' },
    table(
      { class: 'files', onunmount: () => forget(caption) },
      h('caption', { class: 'visually-hidden' }, caption),
      thead(
        null,
        tr(
          null,
          selection
            ? th(
                { scope: 'col', class: 'col-check' },
                input({
                  type: 'checkbox',
                  'aria-label': '保存できるものをすべて選ぶ',
                  checked: selection.all,
                  onchange: (event) => selection.toggleAll(event.target.checked),
                }),
              )
            : null,
          th({ scope: 'col' }, 'ファイル名と保存先'),
          th({ scope: 'col' }, '種類'),
          th({ scope: 'col', class: 'num' }, 'サイズ'),
          th({ scope: 'col' }, '持ち出し状況'),
          selection ? th({ scope: 'col' }, '操作') : null,
        ),
      ),
      tbody(null, files.map((file) => h(FileRow, { key: file.id, file, selection, locked, shifted }))),
    ),
  );
}

function FileRow({ key, file, selection, locked, shifted }) {
  const kind = `${KINDS[file.kind]}${file.service ? `・${service(file.service).name}` : ''}`;
  return tr(
    { key },
    selection
      ? td(
          { class: 'col-check' },
          savable(file)
            ? input({
                type: 'checkbox',
                'aria-label': `${file.name} を選ぶ`,
                checked: selection.has(file),
                onchange: (event) => selection.toggle(file, event.target.checked),
              })
            : null,
        )
      : null,
    td(
      { class: 'col-name' },
      span({ class: 'file-name', translate: 'no' }, file.name),
      span({ class: 'file-path', translate: 'no' }, file.path),
      file.created_at ? span({ class: 'file-size' }, dateTime(file.created_at)) : null,
    ),
    td({ 'data-label': '種類' }, kind),
    td({ 'data-label': 'サイズ', class: 'num' }, bytes(file.size_bytes)),
    td({ 'data-label': '持ち出し状況' }, h(EvacuationBadge, { file })),
    selection
      ? td(
          { class: 'col-actions' },
          savable(file)
            ? [h(SaveButton, { key: 'save', file }), h(NeededButton, { file, locked, shifted })]
            : span({ class: 'file-size' }, '中身は送信していません'),
        )
      : null,
  );
}

// 残さなくてよい成果物は、停止前の警告と自動停止の保留から外せる
function NeededButton({ file, locked, shifted }) {
  if (file.evacuation === 'saved') return null;
  const needed = file.evacuation !== 'not_needed';
  const key = `needed:${file.id}`;
  // 「保存不要」は、この行に出している版についての選択として送る。その後に更新されていれば、サーバーが断る
  const target = { instance: store.server.instance, file: file.id };
  const choice = needed ? { ...target, version: file.version, needed: false } : { ...target, needed: true };
  const seen = remember(key, choice);
  const press = () => {
    if (needed && shifted()) {
      toast('info', '一覧の行がずれた直後だったため、変更しませんでした。対象を確認して、もう一度「保存不要にする」を選んでください。');
      return;
    }
    // 「未保存に戻す」は守る向きの操作なので、いまの表示のとおりに送る
    run('files/evacuation', needed ? seen() : choice, { key });
  };
  return h(
    Button,
    {
      variant: 'quiet',
      disabled: locked || Boolean(transferOf(file)) || isPending(key),
      onclick: press,
      onunmount: () => forget(key),
      'data-act': 'toggle-needed',
    },
    needed ? '保存不要にする' : '未保存に戻す',
  );
}

