// Seconds since the epoch, or the session store's UTC text
// ("2026-12-29 07:42:20"), which has no zone and is not local time.
export function parseTimestamp(ts) {
  if (!ts) return null;
  let value = ts;
  if (typeof ts === 'number') value = ts * 1000;
  else if (/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?$/.test(ts)) value = `${ts.replace(' ', 'T')}Z`;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}

export function basename(path) {
  return String(path || '').split(/[\\/]/).filter(Boolean).pop() || '';
}

export function isImageAttachment(att) {
  const type = String((att && (att.type || att.mime)) || '').toLowerCase();
  const path = String((att && (att.saved_path || att.path || att.file_path || att.name)) || '').toLowerCase();
  return type.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(path);
}

export function isAudioAttachment(att) {
  const type = String((att && (att.type || att.mime)) || '').toLowerCase();
  const path = String((att && (att.saved_path || att.path || att.file_path || att.name)) || '').toLowerCase();
  return type.startsWith('audio/') || /\.(mp3|wav|m4a|aac|flac|ogg|opus)$/i.test(path);
}

export function extractHtmlFromText(text) {
  if (!text) return '';
  const codeBlockRegex = /```(?:html|xml|xhtml)?\s*([\s\S]*?)```/gi;
  let match;
  let lastHtml = '';
  while ((match = codeBlockRegex.exec(text)) !== null) {
    const code = match[1].trim();
    if (code.includes('<html') || code.includes('<!DOCTYPE') || code.includes('<div') ||
        code.includes('<button') || code.includes('<script') || code.includes('<style')) {
      lastHtml = code;
    }
  }
  if (!lastHtml) {
    const htmlTagRegex = /<html[\s\S]*?<\/html>/gi;
    const tagMatch = htmlTagRegex.exec(text);
    if (tagMatch) lastHtml = tagMatch[0];
  }
  return lastHtml;
}

export function ansiToHtml(text) {
  if (!text) return '';
  const ansiRegex = /\x1b\[([0-9;]*)m/g;
  let match;
  let lastIndex = 0;
  let result = '';
  let openSpans = 0;
  while ((match = ansiRegex.exec(text)) !== null) {
    result += escapeHtml(text.slice(lastIndex, match.index));
    const codes = match[1].split(';');
    if (codes.indexOf('0') >= 0 || match[1] === '') {
      while (openSpans > 0) { result += '</span>'; openSpans--; }
    } else {
      const styles = [];
      codes.forEach((code) => {
        if (code === '31') styles.push('color:#ef4444');
        else if (code === '32') styles.push('color:#10b981');
        else if (code === '33') styles.push('color:#f59e0b');
        else if (code === '34') styles.push('color:#3b82f6');
        else if (code === '35') styles.push('color:#8b5cf6');
        else if (code === '36') styles.push('color:#06b6d4');
        else if (code === '1') styles.push('font-weight:bold');
        else if (code === '3') styles.push('font-style:italic');
        else if (code === '4') styles.push('text-decoration:underline');
      });
      if (styles.length > 0) { result += `<span style="${styles.join(';')}">`; openSpans++; }
    }
    lastIndex = ansiRegex.lastIndex;
  }
  result += escapeHtml(text.slice(lastIndex));
  while (openSpans > 0) { result += '</span>'; openSpans--; }
  return result;
}

function linkAnchor(href, label) {
  return `<a href="${href}" target="_blank" rel="noopener noreferrer" class="text-blue-600 dark:text-blue-400 underline break-all">${label}</a>`;
}

export function linkifyHtml(escapedHtml) {
  const urlRe = /\b(https?:\/\/[^\s<>"']+|www\.[^\s<>"']+)/gi;
  return escapedHtml.replace(urlRe, (m) => {
    let url = m;
    let trailing = '';
    while (/[.,!?;:]$/.test(url)) {
      trailing = url.slice(-1) + trailing;
      url = url.slice(0, -1);
    }
    while (url.endsWith(')')) {
      const openCount = (url.match(/\(/g) || []).length;
      const closeCount = (url.match(/\)/g) || []).length;
      if (closeCount <= openCount) break;
      trailing = ')' + trailing;
      url = url.slice(0, -1);
    }
    const href = url.indexOf('www.') === 0 ? 'https://' + url : url;
    return `${linkAnchor(href, url)}${trailing}`;
  });
}

function formatInlineText(text) {
  const markdownLinkRe = /\[([^\]\r\n]+)\]\(((?:https?:\/\/|www\.)(?:[^()\s<>"']|\([^()\s<>"']*\))*)\)/gi;
  let result = '';
  let lastIndex = 0;
  let match;

  while ((match = markdownLinkRe.exec(text)) !== null) {
    result += linkifyHtml(ansiToHtml(text.slice(lastIndex, match.index)));
    const url = match[2];
    const href = url.indexOf('www.') === 0 ? 'https://' + url : url;
    result += linkAnchor(escapeHtml(href), ansiToHtml(match[1]));
    lastIndex = markdownLinkRe.lastIndex;
  }

  return result + linkifyHtml(ansiToHtml(text.slice(lastIndex)));
}

export function formatMessageBody(body) {
  if (!body) return '';
  if (body.indexOf('```') < 0) return formatInlineText(body);
  const parts = body.split(/(```(?:\w+)?[\s\S]*?```)/);
  let result = '';
  for (const part of parts) {
    if (part.indexOf('```') === 0 && part.slice(-3) === '```') {
      const match = part.match(/```(\w+)?\s*([\s\S]*?)```/);
      if (match) {
        const code = match[2];
        const lang = (match[1] || 'code').toUpperCase();
        result += `<details class="code-block my-2 rounded-lg overflow-hidden" style="border:1px solid var(--border-color);background:var(--bg-surface-alt);">`;
        result += `<summary class="px-3 py-1.5 text-xs font-bold cursor-pointer select-none flex justify-between items-center" style="background:var(--bg-surface);color:var(--text-secondary);">`;
        result += `<span>📄 ${lang}</span><span class="text-[10px] opacity-60">click to expand</span></summary>`;
        result += `<pre class="p-3 text-xs font-mono overflow-auto max-h-[250px] whitespace-pre" style="background:#0f172a;color:#e2e8f0;">${escapeHtml(code.trim())}</pre>`;
        result += '</details>';
      } else {
        result += formatInlineText(part);
      }
    } else {
      result += formatInlineText(part);
    }
  }
  return result;
}

export const EXTERNAL_CONTENT_BEGIN = '---BEGIN_UAGENT_EXTERNAL_CONTENT---';
export const EXTERNAL_CONTENT_END = '---END_UAGENT_EXTERNAL_CONTENT---';

// External-data tools (search_web, fetch_url, ...) have their results
// fenced server-side between the BEGIN/END markers above so the model
// treats the payload as data, not instructions. The CLI display unwraps
// the fence before summarizing; do the same here so the fence itself
// never becomes the visible summary or body.
export function unwrapExternalContent(text) {
  const trimmed = String(text || '').trim();
  const prefix = `${EXTERNAL_CONTENT_BEGIN}\n`;
  const suffix = `\n${EXTERNAL_CONTENT_END}`;
  if (trimmed.startsWith(prefix) && trimmed.endsWith(suffix)) {
    return trimmed.slice(prefix.length, trimmed.length - suffix.length);
  }
  return trimmed;
}

// Standard tool-result envelope: {"ok":..., "st":..., "msg":...,
// "d":...}. The summary reads "msg"; the expanded body shows the
// payload "d" instead of the raw envelope mechanics.
export function isToolResultEnvelope(value) {
  return (
    !!value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    'ok' in value &&
    ('msg' in value || 'd' in value)
  );
}

export function toolEnvelopeBodyText(parsed) {
  if (typeof parsed.d === 'string') return parsed.d;
  if (parsed.d !== undefined && parsed.d !== null) {
    return JSON.stringify(parsed.d, null, 2);
  }
  return typeof parsed.msg === 'string' ? parsed.msg : '';
}

export function normalizeToolMessage(msg) {
  const role = String(msg.role || '').toLowerCase();
  const name = String(msg.name || '').toLowerCase();
  const toolLabel = name || 'tool';
  let body = String(msg.content || '');
  if (role !== 'tool') return body;
  const trimmed = unwrapExternalContent(body).trim();
  if (!trimmed) return '';
  let parsed = null;
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try { parsed = JSON.parse(trimmed); } catch (_) {}
  }
  if (parsed && typeof parsed === 'object') {
    if (Array.isArray(parsed.files)) {
      return `${toolLabel}: ${parsed.files.map(f => basename(f)).filter(Boolean).join(', ')}`;
    }
    if (parsed.saved_path) return `${toolLabel}: ${basename(parsed.saved_path)}`;
    if (typeof parsed.message === 'string' && parsed.message.trim()) return `${toolLabel}: ${parsed.message.trim()}`;
    if (typeof parsed.msg === 'string' && parsed.msg.trim()) return `${toolLabel}: ${parsed.msg.trim()}`;
    if (parsed.ok === true) return `${toolLabel}: done`;
    return `${toolLabel}: result`;
  }
  return `${toolLabel}: ${trimmed.split('\n')[0].slice(0, 200)}`;
}

export function getRoleClass(role) {
  switch (String(role).toLowerCase()) {
    case 'user': return 'role-user';
    case 'assistant': return 'role-assistant';
    case 'tool': return 'role-tool';
    case 'system': return 'hidden';
    default: return '';
  }
}
