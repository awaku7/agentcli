import { t } from './i18n.svelte.js';

const _state = $state({
  ws: null,
  connected: false,
  roomId: '',
  projectId: '',
  privateSession: false,
  authnKind: 'local',
  privateMemoryItems: [],
  messages: [],
  status: { busy: false, label: 'IDLE', workdir: '' },
  currentTool: '',
  tokenUsage: { text: '', short: '' },
  modes: { reasoning: 'off', verbosity: 'off', displayReasoning: true },
  webVerbose: false,
  inputHistory: [],
  historyIndex: 0,
  pendingAttachments: [],
  // Sent during a response and not used yet: { id, text, files, joins }.
  pendingMessages: [],
  // Text taken back for editing, until the input area has picked it up.
  returnedText: '',
  currentArtifactHtml: '',
  currentToolHtml: '',
  logLines: [],
  logOpen: false,
  _pendingStreamMsg: false,
  humanAskState: { visible: false, message: '', isPassword: false, choices: [], resolve: null },
});

// Reactive getters
export function getWs() { return _state.ws; }
export function getConnected() { return _state.connected; }
export function getRoomId() { return _state.roomId; }
export function getProjectId() { return _state.projectId; }
export function getPrivateSession() { return _state.privateSession; }
export function getAuthnKind() { return _state.authnKind; }
export function getMessages() { return _state.messages; }
export function getStatus() { return _state.status; }
export function getCurrentTool() { return _state.currentTool; }
export function getTokenUsage() { return _state.tokenUsage; }
export function getModes() { return _state.modes; }
export function getWebVerbose() { return _state.webVerbose; }
export function getInputHistory() { return _state.inputHistory; }
export function getPendingAttachments() { return _state.pendingAttachments; }
export function getPendingMessages() { return _state.pendingMessages; }
export function getReturnedText() { return _state.returnedText; }
export function getCurrentArtifactHtml() { return _state.currentArtifactHtml; }
export function getCurrentToolHtml() { return _state.currentToolHtml; }
export function getLogLines() { return _state.logLines; }
export function getLogOpen() { return _state.logOpen; }
export function getHumanAskState() { return _state.humanAskState; }

// Setters (mutate properties rather than reassign)
export function setWs(v) { _state.ws = v; }
export function setConnected(v) { _state.connected = v; }
export function setRoomId(v) { _state.roomId = v; }
export function setMessages(v) { _state.messages = v; }
export function setStatus(v) { _state.status = v; }
export function setModes(v) { _state.modes = v; }
export function setWebVerbose(v) { _state.webVerbose = v; }
export function setInputHistory(v) { _state.inputHistory = v; }
export function setHistoryIndex(v) { _state.historyIndex = v; }
export function setPendingAttachments(v) { _state.pendingAttachments = v; }
export function setCurrentArtifactHtml(v) { _state.currentArtifactHtml = v; }
export function setHumanAskState(v) { _state.humanAskState = v; }

// Convenience functions
export function setArtifactHtml(html) { _state.currentArtifactHtml = html; }

// Live execution log (worker stdout/stderr lines broadcast by the server).
// Bounded so a long, chatty run cannot grow the page without limit.
const LOG_LINE_LIMIT = 500;
export function appendLogLine(line) {
  if (!line) return;
  const next = [..._state.logLines, line];
  if (next.length > LOG_LINE_LIMIT) next.splice(0, next.length - LOG_LINE_LIMIT);
  _state.logLines = next;
}
export function clearLogLines() { _state.logLines = []; }
export function setLogOpen(v) { _state.logOpen = !!v; }
export function toggleLogPanel() { _state.logOpen = !_state.logOpen; }
export function pushAssistantMessage(text, reasoning) {
  _state._pendingStreamMsg = true;
  _state.messages = [..._state.messages, { role: 'assistant', content: text, reasoning_content: reasoning || '' }];
}
export function addAttachments(files) { _state.pendingAttachments = [..._state.pendingAttachments, ...files]; }
export function removeAttachment(index) { _state.pendingAttachments = _state.pendingAttachments.filter((_, i) => i !== index); }
export function clearAttachments() { _state.pendingAttachments = []; }

export function clearReturnedText() { _state.returnedText = ''; }

function setPendingMessages(messages) {
  _state.pendingMessages = messages || [];
  // One sent just as the response began was shown at once. It belongs where it
  // is used, so only the waiting list shows it until then.
  const waiting = new Set(_state.pendingMessages.map((item) => item.id));
  if (_state.messages.some((item) => waiting.has(item?.client_message_id))) {
    _state.messages = _state.messages.filter((item) => !waiting.has(item?.client_message_id));
  }
}

let reconnectTimer = null;
let messageHandlers = {};

export function getRoomIdFromUrl() {
  try {
    const url = new URL(window.location.href);
    const pathRoom = (url.pathname.match(/^\/room\/([^/]+)/) || [])[1];
    const queryRoom = url.searchParams.get('room');
    return pathRoom || queryRoom || '';
  } catch (_) { return ''; }
}

let privateRoomRequest = null;

function appendConnectionError(message) {
  _state.messages = [
    ..._state.messages,
    { role: 'assistant', content: message },
  ];
}

function openRoomSocket(roomId) {
  _state.roomId = roomId;
  history.replaceState(null, '', `/room/${encodeURIComponent(roomId)}`);
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const lang = document.documentElement.lang || 'en';
  // The times the model reads and writes are those of this browser.
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  const qs = `?room=${encodeURIComponent(roomId)}&lang=${encodeURIComponent(lang)}&tz=${encodeURIComponent(tz)}&utc_offset=${-new Date().getTimezoneOffset()}`;
  const newWs = new WebSocket(`${protocol}//${window.location.host}/ws${qs}`);
  // Reserve CONNECTING sockets too; repeated connect() must not create another.
  _state.ws = newWs;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }

  newWs.onopen = () => {
    if (_state.ws !== newWs) return;
    _state.connected = true;
  };

  newWs.onmessage = (event) => {
    if (_state.ws !== newWs) return;
    const data = JSON.parse(event.data);
    handleWsMessage(data);
  };

  newWs.onclose = (event) => {
    // A replaced socket cannot disconnect the active room or schedule a retry.
    if (_state.ws !== newWs) return;
    _state.connected = false;
    _state.ws = null;
    if (event.code === 1008) {
      appendConnectionError(t('roomUnavailable'));
      return;
    }
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(() => connect(), 2000);
  };

  newWs.onerror = () => newWs.close();
}

async function chooseProjectContext() {
  const projectsResponse = await fetch('/api/me/projects');
  const projectData = await projectsResponse.json().catch(() => ({}));
  if (!projectsResponse.ok || projectData.ok !== true) {
    throw new Error(projectData.error || t('projectsLoadError'));
  }
  const projects = projectData.projects || [];
  if (!projects.length) {
    throw new Error(t('noProjectAccess'));
  }
  let projectId = projectData.bound_project || '';
  if (!projectId && projects.length === 1) projectId = projects[0];
  if (!projectId) {
    projectId = window.prompt(
      t('selectProjectPrompt').replace('{projects}', projects.join(', ')),
      projects[0],
    ) || '';
  }
  if (!projectId || !projects.includes(projectId)) {
    throw new Error(t('projectSelectionRequired'));
  }
  // The private-room API validates this selection against server-side
  // membership and binds it to the opaque room; never treat the browser value
  // itself as authorization or mutate a process-wide project context.
  return projectId;
}

async function createPrivateRoom(projectId = '') {
  const postPrivateRoom = () => fetch('/api/me/private-room', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(projectId ? { project_id: projectId } : {}),
  });
  let response = await postPrivateRoom();
  let data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    try {
      const statusResponse = await fetch('/api/auth/status');
      const status = await statusResponse.json();
      if (status.mode === 'oidc' && status.configured) {
        window.location.assign('/auth/oidc/login');
        return;
      }
    } catch (_) {}
  }
  if (response.status === 403 && (data.error === 'server project binding is required' || data.error === 'project access is not permitted')) {
    projectId = await chooseProjectContext();
    response = await postPrivateRoom();
    data = await response.json().catch(() => ({}));
  }
  if (!response.ok || data.ok !== true || !data.room_id) {
    throw new Error(data.error || t('privateRoomCreateError').replace('{status}', response.status));
  }
  openRoomSocket(data.room_id);
}

export function connect() {
  const ws = _state.ws;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  const room = getRoomIdFromUrl();
  if (room) {
    openRoomSocket(room);
    return;
  }
  if (privateRoomRequest) return;
  privateRoomRequest = createPrivateRoom()
    .catch((error) => {
      appendConnectionError(t('privateSessionStartError').replace('{error}', error.message || error));
    })
    .finally(() => { privateRoomRequest = null; });
}

function setTokenUsage(usage) {
  _state.tokenUsage = { text: usage.text || '', short: usage.short || '' };
}

function handleWsMessage(data) {
  switch (data.type) {
    case 'init':
      _state.privateSession = !!data.private_session;
      _state.projectId = data.project_id || '';
      _state.authnKind = data.authn_kind || 'local';
      if (!_state.privateSession) _state.privateMemoryItems = [];
      _state.messages = data.messages || [];
      _state.inputHistory = data.input_history || [];
      _state.historyIndex = _state.inputHistory.length;
      _state.webVerbose = !!data.web_verbose;
      if (data.status) _state.status = { busy: data.status.busy, label: data.status.label || (data.status.busy ? 'BUSY' : 'IDLE'), workdir: data.status.workdir || '' };
      _state.currentTool = data.current_tool || '';
      setPendingMessages(data.pending_messages);
      if (data.token_usage) setTokenUsage(data.token_usage);
      if (data.modes) _state.modes = {
        reasoning: data.modes.reasoning || 'off',
        verbosity: data.modes.verbosity || 'off',
        displayReasoning: data.modes.display_reasoning !== undefined ? !!data.modes.display_reasoning : true,
      };
      break;
    case 'message':
      {
        const message = data.message;
        const clientMessageId = message?.client_message_id;
        const existingIndex = clientMessageId
          ? _state.messages.findIndex((item) => item?.client_message_id === clientMessageId)
          : -1;
        if (existingIndex >= 0) {
          // Replace the local echo (or duplicate replay) with the server's canonical message.
          _state.messages = _state.messages.map((item, index) =>
            index === existingIndex ? message : item,
          );
        } else {
          _state.messages = [..._state.messages, message];
        }
      }
      _state.currentToolHtml = '';
      break;
    case 'status':
      _state.status = { busy: data.status.busy, label: data.status.label || (data.status.busy ? 'BUSY' : 'IDLE'), workdir: data.status.workdir || '' };
      if (!data.status.busy) _state.currentTool = '';
      break;
    case 'pending_messages':
      setPendingMessages(data.messages);
      break;
    case 'pending_message_returned':
      _state.returnedText = data.text || '';
      addAttachments(data.attachments || []);
      break;
    case 'token_usage':
      setTokenUsage(data.token_usage || {});
      break;
    case 'tool_activity':
      _state.currentTool = data.name || '';
      break;
    case 'modes':
      if (data.modes) _state.modes = {
        reasoning: data.modes.reasoning || 'off',
        verbosity: data.modes.verbosity || 'off',
        displayReasoning: data.modes.display_reasoning !== undefined ? !!data.modes.display_reasoning : true,
      };
      break;
    case 'human_ask':
      // Always open modal on human_ask (message may be empty in edge cases).
      _state.humanAskState = {
        visible: true,
        message: data.message || data.text || '',
        isPassword: !!(data.isPassword ?? data.is_password),
        choices: Array.isArray(data.choices) ? data.choices : [],
        resolve: null,
      };
      break;
    case 'log':
      appendLogLine(data.content || '');
      if (_state.webVerbose) {
        _state.currentToolHtml = data.content_html || data.content || '';
      }
      break;
    case 'reasoning':
      if (messageHandlers.reasoning) messageHandlers.reasoning(data.content || '');
      break;
    case 'assistant_stream_start':
      _state.currentToolHtml = '';
      if (messageHandlers.streamStart) messageHandlers.streamStart(data.id);
      break;
    case 'assistant_stream_delta':
      if (messageHandlers.streamDelta) messageHandlers.streamDelta(data.id, data.delta);
      break;
    case 'assistant_stream_replace':
      if (messageHandlers.streamReplace) messageHandlers.streamReplace(data.id, data.content);
      break;
    case 'assistant_stream_end':
    case 'assistant_stream_interrupted':
      if (messageHandlers.streamEnd) messageHandlers.streamEnd(data.id);
      break;
    case 'image_event':
      if (messageHandlers.imageEvent) messageHandlers.imageEvent(data);
      break;
  }
}

export function onMessage(type, handler) {
  messageHandlers[type] = handler;
  return () => { delete messageHandlers[type]; };
}

// The server has the uploaded file and reads it from there. Sending its bytes
// back would only fill the message, which has a size limit: a few photos were
// enough to close the connection and lose the message.
function withoutUploadedBytes(attachment) {
  if (!attachment?.data_url || !(attachment.saved_path || attachment.path)) return attachment;
  const { data_url: _bytes, ...rest } = attachment;
  return rest;
}

export function sendUserInput(text, attachments) {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  const clientMessageId = globalThis.crypto?.randomUUID?.()
    || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const safeAttachments = attachments || [];
  try {
    ws.send(JSON.stringify({
      type: 'user_input',
      text,
      attachments: safeAttachments.map(withoutUploadedBytes),
      client_message_id: clientMessageId,
    }));
  } catch (_) {
    return false;
  }
  // Render immediately instead of waiting for worker/provider initialization.
  // The corresponding server event replaces this local echo. During a response
  // the message waits, and appears where it is used.
  if (!_state.status.busy) {
    _state.messages = [
      ..._state.messages,
      {
        role: 'user',
        content: text,
        attachments: safeAttachments,
        client_message_id: clientMessageId,
        timestamp: new Date().toISOString(),
      },
    ];
  }
  if (text) {
    _state.inputHistory = [..._state.inputHistory, text];
  }
  _state.historyIndex = _state.inputHistory.length;
  return true;
}

export function sendCommand(text) {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  try {
    ws.send(JSON.stringify({ type: 'command', text }));
  } catch (_) {
    return false;
  }
  return true;
}

export function sendDisplayReasoningToggle() {
  return sendCommand(':r');
}

export function sendInterrupt() {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ type: 'interrupt' }));
}

// Take a waiting message back into the input area, or keep it for the next turn.
export function withdrawPendingMessage(id, edit) {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ type: 'pending_withdraw', id, edit }));
}

export function sendSetModes(reasoning, verbosity) {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  try {
    ws.send(JSON.stringify({ type: 'set_modes', reasoning, verbosity }));
  } catch (_) {
    return false;
  }
  return true;
}

export function sendHumanAskResponse(text, isPassword) {
  const ws = _state.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ type: 'human_ask_response', text, is_password: isPassword }));
  _state.humanAskState = { visible: false, message: '', isPassword: false, choices: [], resolve: null };
}

export async function uploadFiles(fileList) {
  const files = Array.from(fileList);
  if (!files.length) return [];
  const fd = new FormData();
  fd.append('room', _state.roomId);
  files.forEach((f) => { fd.append('files', f, f.name); });
  const resp = await fetch('/upload', { method: 'POST', body: fd });
  const data = await resp.json();
  if (!data.ok) throw new Error(data.error || 'upload failed');
  return data.files || [];
}

export async function fetchToolsEnabled() {
  try {
    const resp = await fetch('/api/tools-enabled');
    const data = await resp.json();
    return data.enabled;
  } catch (_) { return undefined; }
}

export async function setToolsEnabled(enabled) {
  try {
    const resp = await fetch('/api/tools-enabled', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      return { ok: false, error: data.error || `Request failed (${resp.status}).` };
    }
    return { ok: true, enabled: data.enabled };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

export async function fetchSettingsCatalog() {
  try {
    const resp = await fetch('/api/settings/catalog');
    const data = await resp.json();
    if (!resp.ok) return undefined;
    return data.settings;
  } catch (_) { return undefined; }
}

export async function setSetting(name, value) {
  try {
    const resp = await fetch('/api/settings/catalog', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, value }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      return { ok: false, error: data.error || `Request failed (${resp.status}).` };
    }
    return { ok: true, setting: data.setting };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function privateMemoryContext() {
  return {
    project_id: _state.projectId,
    ...(_state.privateSession ? { room_id: _state.roomId } : {}),
  };
}

function usesPrincipalMemoryApi() {
  return _state.privateSession || _state.authnKind !== 'local';
}

function privateMemoryQuery() {
  const params = new URLSearchParams(privateMemoryContext());
  return params.toString();
}

export async function fetchMemories() {
  try {
    const url = usesPrincipalMemoryApi()
      ? `/api/me/memories?${privateMemoryQuery()}`
      : '/api/memories';
    const resp = await fetch(url);
    const data = await resp.json();
    if (usesPrincipalMemoryApi() && data.ok) {
      _state.privateMemoryItems = data.memories || [];
      data.memories = _state.privateMemoryItems.map((item) => ({
        ...item,
        idx: item.memory_id,
      }));
    }
    // The server's text is in the zone of its machine.
    for (const item of data.memories || []) {
      if (item.ts) item.datetime = new Date(item.ts * 1000).toLocaleString();
    }
    return data;
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function addMemory(note) {
  try {
    const privateSession = usesPrincipalMemoryApi();
    const resp = await fetch(privateSession ? '/api/me/memories' : '/api/memories', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(privateSession
        ? { ...privateMemoryContext(), note }
        : { note }),
    });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function updateMemory(index, note) {
  try {
    if (usesPrincipalMemoryApi()) {
      const memory = _state.privateMemoryItems.find((item) => item.memory_id === index);
      if (!memory) return { ok: false, error: 'Memory is no longer available.' };
      const resp = await fetch(`/api/me/memories/${encodeURIComponent(memory.memory_id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...privateMemoryContext(),
          note,
          expected_revision: memory.revision,
        }),
      });
      return await resp.json();
    }
    const resp = await fetch(`/api/memories/${index}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ note }),
    });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function deleteMemory(index) {
  try {
    if (usesPrincipalMemoryApi()) {
      const memory = _state.privateMemoryItems.find((item) => item.memory_id === index);
      if (!memory) return { ok: false, error: 'Memory is no longer available.' };
      const resp = await fetch(`/api/me/memories/${encodeURIComponent(memory.memory_id)}`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...privateMemoryContext(),
          expected_revision: memory.revision,
        }),
      });
      return await resp.json();
    }
    const resp = await fetch(`/api/memories/${index}`, { method: 'DELETE' });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function fetchLogs(page = 1, perPage = 15, search = '') {
  try {
    const params = new URLSearchParams({ page, per_page: perPage });
    if (search.trim()) params.set('q', search.trim());
    const resp = await fetch(`/api/logs?${params}`);
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

// Open a session of the history list in the way its kind needs.
export async function openStoredSession(session) {
  const openRoom = (roomId) => {
    window.location.href = `/room/${encodeURIComponent(roomId)}`;
    return { ok: true };
  };
  if (session.room_id) return openRoom(session.room_id);
  if (!_state.privateSession) {
    return sendCommand(`:load "${session.path}"`) ? { ok: true } : { ok: false };
  }
  // A private room is bound to one session, so a session made outside the Web
  // is continued as a copy in a room of its own.
  try {
    const resp = await fetch('/api/me/private-room', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source_session_id: session.path }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.room_id) return { ok: false, error: data.error };
    return openRoom(data.room_id);
  } catch (err) { return { ok: false, error: String(err) }; }
}

export async function fetchProfile() {
  try {
    const resp = await fetch(usesPrincipalMemoryApi() ? '/api/me/profile' : '/api/profile');
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function clearProfile() {
  try {
    if (usesPrincipalMemoryApi()) {
      return await updateProfile({ environment: {}, preferences: [], constraints: [] });
    }
    const resp = await fetch('/api/profile/clear', { method: 'POST' });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function profileFromLogs() {
  try {
    const resp = await fetch('/api/profile/fromlog', { method: 'POST' });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function updateProfile(profile) {
  try {
    const resp = await fetch(usesPrincipalMemoryApi() ? '/api/me/profile' : '/api/profile', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(profile),
    });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export async function postApiCommand(command, roomId) {
  try {
    const resp = await fetch('/api/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ room_id: roomId, command }),
    });
    return await resp.json();
  } catch (_) { return { ok: false, error: String(_) }; }
}

export { _state as state };
