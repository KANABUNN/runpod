import { h, tags } from '../lib/vdom.js';
import { Icon } from './icons.js';
import { Badge, Button, DemoResultTag, Progress } from './ui.js';
import { SettingList } from './fields.js';
import { isPending, run, saveFiles } from '../actions.js';
import { isKnown, store } from '../store.js';
import { bytes, clock } from '../lib/format.js';

const { article, audio, details, div, figcaption, figure, h3, img, p, span, summary } = tags;

const contentUrl = (file) => `api/files/content?id=${encodeURIComponent(file.id)}`;

const EVACUATION = {
  unsaved: ['warn', 'alert', '未保存'],
  // 渡したが、書き終えたことを確かめられない。未保存と同じように、停止前の警告と自動停止の保留の対象にする
  unconfirmed: ['warn', 'question', '保存未確認'],
  saved: ['ready', 'check', '手元に保存済み'],
  not_needed: ['off', 'skip', '保存不要'],
  local_original: ['off', 'info', '元ファイルは手元'],
  persistent: ['ready', 'lock', '停止後も残る'],
};

export const transferOf = (file) =>
  store.server.transfers.find((transfer) => transfer.files.includes(file.id));

export function EvacuationBadge({ file }) {
  const transfer = transferOf(file);
  if (transfer) return h(Badge, { tone: 'progress' }, `転送中 ${Math.round(transfer.progress * 100)}%`);
  const [tone, icon, text] = EVACUATION[file.evacuation];
  return h(Badge, { tone, icon }, text);
}

export function SaveButton({ file, variant = 'plain' }) {
  return h(
    Button,
    {
      variant,
      icon: 'save',
      busy: isPending(`save:${file.id}`) || Boolean(transferOf(file)),
      disabled: !isKnown() || Boolean(store.server.pod.blocked_reason),
      onclick: () => saveFiles([file.id]),
      'data-act': 'save-file',
    },
    file.evacuation === 'saved' || file.evacuation === 'unconfirmed' ? 'もう一度保存' : '手元に保存',
  );
}

const IMAGE_HEIGHT = 440;

function Preview({ file }) {
  if (file.media === 'image') {
    // 読み込む前から枠を確保し、下のボタンが動かないようにする
    const { width, height } = file.preview;
    return img({
      src: contentUrl(file),
      alt: `デモ結果：${file.title}`,
      loading: 'lazy',
      style: {
        width: `min(100%, ${Math.round((IMAGE_HEIGHT * width) / height)}px)`,
        'aspect-ratio': `${width} / ${height}`,
      },
    });
  }
  if (file.media === 'audio') {
    return audio({ controls: true, preload: 'metadata', src: contentUrl(file), 'aria-label': file.title });
  }
  return file.media === 'score' ? h(Score, { score: file.preview }) : null;
}

const SAMPLE_NOTE = {
  audio: '確認用の音です。実際の音声や楽曲ではありません。入力内容や詳細設定は反映していません。',
  image: '同梱の見本画像です。入力内容や詳細設定は反映していません。',
  score: '同梱の見本譜面です。選んだファイルは読み取らず、詳細設定も反映していません。',
};

// 実行した時点の設定。あとから入力を変えても、ここは変わらない
export function UsedSettings({ job, title = 'この依頼の設定' }) {
  if (!job?.settings.length) return null;
  const changed = job.settings.filter((line) => line.changed).length;
  return details(
    { class: 'run-settings' },
    summary(null, changed ? `${title}（詳細の変更 ${changed}件）` : title),
    h(SettingList, { lines: job.settings }),
  );
}

export function Results({ service }) {
  const { files, jobs } = store.server;
  const outputs = files.filter((file) => file.service === service && file.kind === 'output').reverse();
  const recent = jobs.filter((job) => job.service === service);
  const active = recent.filter((job) => job.status === 'running' || job.status === 'queued');
  const failed = recent.filter((job) => job.status === 'failed').slice(0, 1);
  // 見本のない形式を選んだ採譜。受け取るファイルがないので、選択の結果だけを伝える
  const checked = recent.filter((job) => job.status === 'done' && job.note);
  const finished = [
    ...outputs.map((file) => ({ at: file.created_at, view: h(Output, { file }) })),
    ...checked.map((job) => ({ at: job.finished_at, view: h(CheckedOnly, { job }) })),
  ].sort((a, b) => b.at.localeCompare(a.at));
  return div(
    { class: 'results' },
    active.map((job) => h(JobCard, { key: job.id, job })),
    failed.map((job) =>
      div(
        { key: job.id, class: 'result result-failed' },
        h(Icon, { name: 'alert', size: 22 }),
        div(
          null,
          h3(null, `失敗：${job.title}`),
          p(null, '処理が途中で失敗しました。入力内容は残っています。もう一度実行してください。詳しくは「ログ・復旧」で確認できます。'),
        ),
      ),
    ),
    finished.map((item) => item.view),
    active.length || finished.length || failed.length
      ? null
      : div(
          { class: 'result-empty' },
          p(null, 'まだ結果はありません。'),
          p(null, '入力して実行すると、ここにデモ結果が並びます。'),
        ),
  );
}

function Output({ file }) {
  return article(
    { key: file.id, class: `result result-${file.media}` },
    figure(
      null,
      h(Preview, { file }),
      figcaption(
        null,
        div({ class: 'result-title' }, h(DemoResultTag), h3(null, file.title)),
        p({ class: 'result-note' }, SAMPLE_NOTE[file.media]),
        p(
          { class: 'result-meta' },
          span({ class: 'file-name', translate: 'no' }, file.name),
          span(null, `${bytes(file.size_bytes)}・${clock(file.created_at)}`),
        ),
      ),
    ),
    div({ class: 'result-actions' }, h(EvacuationBadge, { file }), h(SaveButton, { file })),
    h(UsedSettings, { job: store.server.jobs.find((job) => job.id === file.job) }),
  );
}

function CheckedOnly({ job }) {
  return article(
    { key: job.id, class: 'result' },
    div({ class: 'result-title' }, h(DemoResultTag), h3(null, job.title)),
    p({ class: 'result-note' }, job.note),
    h(UsedSettings, { job }),
  );
}

function JobCard({ key, job }) {
  const waiting = job.status === 'queued';
  return div(
    { key, class: 'result result-job' },
    h(Badge, waiting ? { tone: 'off', icon: 'clock' } : { tone: 'busy' }, waiting ? '待ち' : '処理中'),
    h3(null, job.title),
    waiting
      ? h(
          Button,
          {
            variant: 'small',
            disabled: Boolean(store.server.pod.blocked_reason) || isPending(`cancel:${job.id}`),
            onclick: () => run('jobs/cancel', { job: job.id }, { key: `cancel:${job.id}` }),
          },
          '待ちを取り消す',
        )
      : isKnown()
        ? h(Progress, { value: job.progress, name: job.title })
        : p({ class: 'result-note' }, '進み具合は確認できません。'),
    h(UsedSettings, { job }),
  );
}

// --- 譜面の見本 -------------------------------------------------------

const LINE_GAP = 9;
const STEP_ORDER = 'CDEFGAB';
const BOTTOM_LINE = 4 * 7 + 2; // いちばん下の線は E4
const PER_ROW = 4;
const ROW_HEIGHT = 96;
const LEFT = 38;
const MEASURE_WIDTH = 132;

function Note({ x, y, length }) {
  const open = length >= 4;
  const parts = [
    h('ellipse', {
      cx: x,
      cy: y,
      rx: 5.6,
      ry: 4,
      transform: `rotate(-18 ${x} ${y})`,
      class: open ? 'note-open' : 'note-fill',
    }),
  ];
  if (length < 8) parts.push(h('path', { d: `M${x + 5.2} ${y - 1.5}V${y - 27}`, class: 'note-line' }));
  if (length === 1) parts.push(h('path', { d: `M${x + 5.2} ${y - 27}q1 8 8 13`, class: 'note-line' }));
  if (length === 3) parts.push(h('circle', { cx: x + 11, cy: y - 2, r: 1.8, class: 'note-fill' }));
  return parts;
}

function Score({ score }) {
  const rows = Math.ceil(score.measures.length / PER_ROW);
  const width = LEFT + PER_ROW * MEASURE_WIDTH + 8;
  const shapes = [];
  for (let row = 0; row < rows; row += 1) {
    const top = row * ROW_HEIGHT + 34;
    for (let line = 0; line < 5; line += 1) {
      shapes.push(h('path', { d: `M4 ${top + line * LINE_GAP}H${width - 4}`, class: 'staff' }));
    }
    shapes.push(h('text', { x: 8, y: top + 4 * LINE_GAP + 3, class: 'clef' }, '𝄞'));
  }
  score.measures.forEach((measure, index) => {
    const top = Math.floor(index / PER_ROW) * ROW_HEIGHT + 34;
    const start = LEFT + (index % PER_ROW) * MEASURE_WIDTH;
    shapes.push(
      h('path', { d: `M${start + MEASURE_WIDTH} ${top}v${4 * LINE_GAP}`, class: 'staff' }),
      h('text', { x: start + 8, y: top - 16, class: 'chord' }, measure.chord),
    );
    let position = 0;
    for (const { step, octave, length } of measure.notes) {
      const height = octave * 7 + STEP_ORDER.indexOf(step) - BOTTOM_LINE;
      const x = start + 16 + (position / 8) * (MEASURE_WIDTH - 22);
      shapes.push(...h(Note, { x, y: top + 4 * LINE_GAP - (height * LINE_GAP) / 2, length }));
      position += length;
    }
  });
  return div(
    { class: 'score' },
    h(
      'svg',
      {
        viewBox: `0 0 ${width} ${rows * ROW_HEIGHT}`,
        role: 'img',
        'aria-label': `デモの譜面。4分の4拍子、${score.measures.length}小節`,
      },
      shapes,
    ),
  );
}

