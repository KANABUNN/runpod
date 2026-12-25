// 管理画面サーバー（このPCの中）との通信。
// アドレスは相対指定にし、後からJupyterなどの配下に置いても動くようにしている。

import { store, update } from './store.js';

const TIMEOUT = 5000;
const FAILURES_UNTIL_OFFLINE = 2;
const OFFLINE_REASON = '管理画面サーバーに接続できないため、操作できません。';

export class ApiError extends Error {
  constructor(code, message, field = null) {
    super(message);
    this.code = code;
    this.field = field; // 直す入力項目
  }
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(`api/${path}`, { ...options, signal: AbortSignal.timeout(TIMEOUT) });
  } catch {
    throw new ApiError('OFFLINE', '管理画面サーバーに接続できません。起動しているか確認してください。');
  }
  return response;
}

async function json(path, options) {
  const response = await request(path, options);
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) {
    const { code = 'ERROR', message = '操作に失敗しました。', field } = body?.error ?? {};
    throw new ApiError(code, message, field);
  }
  return body;
}

export const post = (name, payload) =>
  json(name, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });

export async function download(path) {
  const response = await request(path);
  // 途中で切れた場合も、受け取れなかったものとして扱う
  const blob = response.ok ? await response.blob().catch(() => null) : null;
  if (!blob) throw new ApiError('DOWNLOAD', 'ファイルを受け取れませんでした。');
  return blob;
}

let failures = 0;

// 届いた順番が前後しても、古い状態で上書きしない
export function accept(state) {
  const current = store.server;
  if (current && current.instance === state.instance && current.sequence > state.sequence) return;
  const restarted = current && current.instance !== state.instance;
  failures = 0;
  update((s) => {
    s.server = state;
    s.online = true;
    s.receivedAt = new Date();
    if (restarted) forgetSession(s);
  });
}

// デモの初期化やサーバーの再起動では、前の状態に基づく表示を残さない
function forgetSession(s) {
  s.ui.dialog = null;
  s.ui.selected.clear();
  s.ui.settings = null;
  s.ui.errors = {};
  // 番号は1から振り直されるので、残すと、同じ番号になった別のメッセージに前の画像が出る
  s.ui.chatPreviews.clear();
  for (const form of Object.values(s.ui.forms)) form.refused = null;
  s.logs = { id: -1, entries: [] };
}

// 切れている間は、最後に受け取った内容を表示だけに使う。
// つながると accept が全体を置き換えるので、元に戻す処理は要らない
function goOffline(s) {
  if (!s.online) return;
  s.online = false;
  if (!s.server) return;
  s.server = {
    ...s.server,
    pod: { ...s.server.pod, blocked_reason: OFFLINE_REASON },
    services: s.server.services.map((item) => ({
      ...item,
      start_reason: OFFLINE_REASON,
      end_reason: OFFLINE_REASON,
      job_reason: OFFLINE_REASON,
    })),
  };
}

export async function refresh() {
  try {
    accept(await json('state'));
    if (store.server.log_id !== store.logs.id || store.logs.id === -1) {
      const logs = await json('logs');
      update((s) => {
        s.logs = { id: logs.log_id, entries: logs.entries };
      });
    }
  } catch (error) {
    if (error.code !== 'OFFLINE') throw error;
    failures += 1;
    if (failures >= FAILURES_UNTIL_OFFLINE) update(goOffline);
  }
}

export async function loadMeta() {
  const meta = await json('meta');
  update((s) => {
    s.meta = meta;
  });
}

// 起動・処理・転送の途中は細かく、落ち着いているときは1秒ごとに確認する。
// この定期通信は、アイドル停止の判定では利用者の操作に数えない。
function interval() {
  const { server } = store;
  if (!store.online || !server) return 1500;
  const moving = server.operation || server.queue.running || server.transfers.length;
  return moving ? 350 : 1000;
}

export function startPolling() {
  const loop = async () => {
    try {
      if (!store.meta) await loadMeta();
      await refresh();
    } catch (error) {
      if (error.code !== 'OFFLINE') console.error(error);
      else await refresh();
    }
    setTimeout(loop, interval());
  };
  loop();
}
