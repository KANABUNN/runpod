import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { Note } from './ui.js';
import { THEMES, chooseTheme, currentTheme, themeWarning } from '../theme.js';

const { div, input, label, span } = tags;

// 上部のメニューと「設定」で同じ選択肢を使う。選んだ時点で画面全体に反映する。
// onpick は、マウスやタッチで選び終えたときと、Enterで決めたときに呼ぶ
export function ThemeChoices({ name, title = 'theme-menu-title', notes, onpick }) {
  const current = currentTheme();
  const warning = themeWarning();
  return [
    div(
      { class: `pill-row${notes ? ' pill-cards' : ' theme-list'}`, role: 'radiogroup', 'aria-labelledby': title },
      THEMES.map((theme) =>
        label(
          { key: theme.value, class: 'pill' },
          input({
            type: 'radio',
            name,
            value: theme.value,
            checked: theme === current,
            autofocus: Boolean(onpick) && theme === current,
            onchange: () => chooseTheme(theme.value),
            onclick: (event) => event.detail && onpick?.(),
            onkeydown: (event) => event.key === 'Enter' && onpick?.(),
          }),
          span(
            null,
            span({ class: 'pill-label' }, h(Icon, { name: theme.icon, size: 18 }), theme.label),
            notes ? span({ class: 'pill-note' }, theme.note) : null,
          ),
        ),
      ),
    ),
    warning ? h(Note, { icon: 'alert', tone: 'warn' }, warning) : null,
  ];
}
