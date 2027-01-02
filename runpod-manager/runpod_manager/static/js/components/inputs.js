import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { bytes } from '../lib/format.js';

const { button, div, fieldset, input, label, legend, p, span } = tags;

// 選択肢をすべて見せて選ばせる。矢印キーで移動できる標準のラジオボタンを使う
export function Choices({ name, title, options, value, onchange }) {
  return fieldset(
    { class: 'pills' },
    legend(null, title),
    div(
      { class: 'pill-row' },
      options.map((option) =>
        label(
          { key: option.value, class: 'pill' },
          input({
            type: 'radio',
            name,
            value: option.value,
            checked: option.value === value,
            onchange: () => onchange(option.value),
          }),
          span(null, option.label),
        ),
      ),
    ),
  );
}

// ファイル選択。選んだだけでは、どこにも送らない。デモでは、送信しても中身は送らない
export function FilePicker({ id, title, accept, multiple, disabled, onpick, name, description }) {
  return label(
    { class: `file-picker${disabled ? ' file-picker-off' : ''}` },
    input({
      type: 'file',
      id,
      accept,
      multiple: Boolean(multiple),
      disabled: Boolean(disabled),
      'aria-labelledby': name ? `${name} ${id}-pick` : null,
      'aria-describedby': description,
      onchange: (event) => {
        const files = [...event.target.files];
        event.target.value = ''; // 同じファイルをもう一度選べるようにする
        if (files.length) onpick(files);
      },
    }),
    span({ class: 'button button-plain' }, h(Icon, { name: 'attach' }), span({ id: `${id}-pick` }, title)),
  );
}

export const PRIVACY =
  '選んだファイルは送信しません。使うのはファイル名とサイズだけで、中身はこの画面でのプレビューにだけ使います。';

export function PickedFile({ file, onremove }) {
  return div(
    { class: 'picked' },
    div(
      { class: 'picked-text' },
      span({ class: 'file-name', translate: 'no' }, file.name),
      span({ class: 'file-size' }, bytes(file.size)),
    ),
    button(
      { type: 'button', class: 'icon-button', 'aria-label': `${file.name} の選択をやめる`, onclick: onremove },
      h(Icon, { name: 'close', size: 18 }),
    ),
  );
}

export const PrivacyNote = () =>
  p({ class: 'privacy' }, h(Icon, { name: 'lock', size: 16 }), span(null, PRIVACY));

const TRANSFER =
  '送信すると画像がPodに転送されます。選んだだけでは送りません。' +
  '会話と画像はPodのメモリーの中だけで扱い、ファイルには保存しません。「新しい会話」を始めると消えます。';

/** 実モデル用の会話で、画像を送ることと、実際の上限を伝える。 */
export const TransferNote = ({ limits }) =>
  div(
    { class: 'transfer-note' },
    p({ class: 'privacy' }, h(Icon, { name: 'lock', size: 16 }), span(null, TRANSFER)),
    p({ class: 'privacy' }, h(Icon, { name: 'image', size: 16 }), span(null, `使える画像：${limits}`)),
  );
