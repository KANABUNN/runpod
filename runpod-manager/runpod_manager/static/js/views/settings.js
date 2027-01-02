import { h, tags } from '../lib/vdom.js';
import { Button, Card, Field, Note, Switch } from '../components/ui.js';
import { ThemeChoices } from '../components/theme-choices.js';
import { ApiError, accept, post } from '../api.js';
import { isPending, openDialog, toast } from '../actions.js';
import { store, update } from '../store.js';

const { dd, div, dl, dt, form, h1, input, p, span } = tags;

const FIELDS = ['rate', 'idle_enabled', 'idle_minutes', 'notice_minutes', 'extend_minutes'];

// 保存前の入力。サーバーの更新で上書きされないよう、画面側に持つ
function draft() {
  const { settings } = store.server;
  return store.ui.settings ?? Object.fromEntries(FIELDS.map((name) => [name, settings[name]]));
}

const change = (values) =>
  update((s) => {
    s.ui.settings = { ...draft(), ...values };
    delete s.ui.errors.settings;
  });

async function save() {
  const values = draft();
  update((s) => s.ui.pending.add('settings'));
  try {
    const result = await post('settings', {
      rate: String(values.rate).trim(),
      idle_enabled: values.idle_enabled,
      idle_minutes: Number(values.idle_minutes),
      notice_minutes: Number(values.notice_minutes),
      extend_minutes: Number(values.extend_minutes),
    });
    accept(result.state);
    update((s) => {
      s.ui.settings = null;
      delete s.ui.errors.settings;
    });
    toast('success', '設定を保存しました。');
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    update((s) => {
      s.ui.errors.settings = error.message;
    });
  } finally {
    update((s) => s.ui.pending.delete('settings'));
  }
}

function NumberField({ name, title, hint, unit, min, max, step = 1, disabled }) {
  const id = `setting-${name}`;
  return h(
    Field,
    { id, title, hint },
    div(
      { class: 'number' },
      input({
        id,
        type: 'number',
        inputmode: step < 1 ? 'decimal' : 'numeric',
        min,
        max,
        step,
        disabled: Boolean(disabled),
        value: String(draft()[name]),
        'aria-describedby': `${id}-hint`,
        oninput: (event) => change({ [name]: event.target.value }),
      }),
      span(null, unit),
    ),
  );
}

// 選ぶとすぐに反映する。デモの「設定を保存」とは別に扱い、停止の判定でも操作に数えない
export const AppearanceCard = () =>
  div(
    { 'data-no-activity': '' },
    h(
      Card,
      { id: 'appearance-title', icon: 'light', title: '外観' },
      p(
        { class: 'card-text' },
        '画面全体の配色を選びます。選ぶとすぐに切り替わり、次に起動したときも同じ配色で開きます。',
      ),
      h(ThemeChoices, { name: 'theme', title: 'appearance-title', notes: true }),
    ),
  );

export function SettingsView() {
  const values = draft();
  const { settings } = store.server;
  const changed = FIELDS.some((name) => String(values[name]) !== String(settings[name]));
  const error = store.ui.errors.settings;
  return div(
    { class: 'view view-narrow' },
    h1({ tabindex: '-1' }, '設定'),
    h(AppearanceCard),
    form(
      {
        novalidate: true,
        class: 'settings',
        onsubmit: (event) => {
          event.preventDefault();
          save();
        },
      },
      h(
        Card,
        { id: 'rate-title', icon: 'meter', title: '料金の推定（デモ用）' },
        h(NumberField, {
          name: 'rate',
          title: '参考単価',
          unit: '米ドル／時',
          min: 0.01,
          max: 100,
          step: 0.01,
          hint: '0.60は前回確認した値で、GPUと一時ディスクを含みます。いまの実際の単価ではありません。変更すると、今回の稼働全体を新しい単価で計算し直します。',
        }),
      ),
      h(
        Card,
        { id: 'idle-settings-title', icon: 'power', title: 'アイドル停止' },
        p({ class: 'card-text' }, '操作がない状態が続いたときに、予告してからPodを停止します。'),
        h(
          Switch,
          {
            checked: values.idle_enabled,
            onchange: (event) => change({ idle_enabled: event.target.checked }),
            'data-act': 'idle-enabled',
          },
          `アイドル停止を使う（いまの選択：${values.idle_enabled ? '有効' : '無効'}）`,
        ),
        div(
          { class: 'field-grid' },
          h(NumberField, { name: 'idle_minutes', title: '予告までの時間', unit: '分', min: 1, max: 720, disabled: !values.idle_enabled, hint: '操作がないまま、この時間が過ぎると予告します。' }),
          h(NumberField, { name: 'notice_minutes', title: '予告から停止まで', unit: '分', min: 1, max: 60, disabled: !values.idle_enabled, hint: 'この間に、延長か取り消しを選べます。' }),
          h(NumberField, { name: 'extend_minutes', title: '延長1回の時間', unit: '分', min: 5, max: 240, disabled: !values.idle_enabled, hint: '「延長する」を押したときに延ばす時間です。' }),
        ),
        h(Note, { icon: 'pause' }, '処理中・待ち行列あり・転送中・未保存や保存未確認の成果物あり・状態不明のときは、自動停止を保留します。理由がなくなると、0分から数え直します。'),
      ),
      div(
        { class: 'form-actions' },
        h(
          Button,
          { type: 'submit', variant: 'primary', icon: 'check', busy: isPending('settings'), disabled: !changed || !store.online, 'data-act': 'save-settings' },
          '設定を保存',
        ),
        changed ? span({ class: 'form-reason' }, '保存していない変更があります。') : null,
      ),
      error ? p({ class: 'field-message', role: 'alert' }, error) : null,
    ),
    h(
      Card,
      { id: 'target-title', icon: 'lock', title: '接続先' },
      dl(
        { class: 'facts' },
        div(null, dt(null, 'いまの接続先'), dd(null, '模擬Pod（架空のデータ）')),
        div(null, dt(null, '実機への接続'), dd(null, 'この試作版には含まれていません。切り替える設定もありません。')),
        div(null, dt(null, 'この画面を開ける範囲'), dd(null, 'このPCの中だけ（127.0.0.1）')),
        div(null, dt(null, '版'), dd({ translate: 'no' }, store.meta.version)),
      ),
    ),
    h(
      Card,
      { id: 'reset-title', icon: 'refresh', title: 'デモの初期化' },
      p({ class: 'card-text' }, '料金、設定、ログ、会話、成果物を消し、最初の状態に戻します。'),
      div(
        { class: 'button-row' },
        h(
          Button,
          {
            icon: 'refresh',
            disabled: !store.online,
            onclick: () => openDialog({ type: 'reset' }),
            'data-act': 'reset-demo',
          },
          'デモを初期化',
        ),
      ),
    ),
  );
}
