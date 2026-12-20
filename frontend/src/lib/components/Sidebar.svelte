<script>
// Biome does not resolve references from this component's Svelte markup.
// biome-ignore-all lint/correctness/noUnusedImports: template expressions use these imports.
// biome-ignore-all lint/correctness/noUnusedVariables: template expressions use these declarations.
import { onMount } from "svelte";
import { t } from "../../lib/i18n.svelte.js";
import { fetchLogs, getRoomId } from "../../lib/stores.svelte.js";

let { onClose, onOpenPanel } = $props();
let roomId = $derived(getRoomId());
let sessions = $state([]);
let loading = $state(false);
let error = $state("");
let query = $state("");
let searchTimer;
let requestSequence = 0;
let filteredSessions = $derived(
	sessions.filter((session) => {
		const text =
			`${session.summary || ""} ${session.first_message || ""} ${session.project || ""} ${session.name || ""} ${session.path || ""}`.toLowerCase();
		return !query.trim() || text.includes(query.trim().toLowerCase());
	}),
);

async function loadSessions() {
	const sequence = ++requestSequence;
	loading = true;
	error = "";
	try {
		const result = await fetchLogs(1, 30, query.trim());
		if (sequence !== requestSequence) return;
		if (result.ok === false) {
			error = t('sessionsLoadError');
		} else {
			sessions = result.logs || [];
		}
	} catch {
		if (sequence === requestSequence) {
			error = t('sessionsLoadError');
		}
	} finally {
		if (sequence === requestSequence) loading = false;
	}
}

function scheduleSearch() {
	clearTimeout(searchTimer);
	++requestSequence; // Reject responses to older searches.
	searchTimer = setTimeout(loadSessions, 250);
}

function openSession(session) {
	if (!session?.path) return;
	if (session.room_id) {
		// Reopen the original authorized Web Room. Do not send :load with a
		// session ID: authenticated rooms intentionally block cross-room loads.
		window.location.href = `/room/${encodeURIComponent(session.room_id)}`;
	} else {
		// Legacy local JSONL sessions have no durable Room binding.
		window.dispatchEvent(
			new CustomEvent("uag-load-session", { detail: { path: session.path } }),
		);
	}
	onClose?.();
}

function newSession() {
	// Start without a room ID so the app creates an authorized private Room
	// through /api/me/private-room instead of opening an unregistered URL.
	window.location.href = "/";
}

function formatTime(ts) {
	if (!ts) return "";
	const date = new Date(typeof ts === "number" ? ts * 1000 : ts);
	if (Number.isNaN(date.getTime())) return "";
	return date.toLocaleString(undefined, {
		month: "short",
		day: "numeric",
		hour: "2-digit",
		minute: "2-digit",
	});
}

function sessionTitle(session) {
	return session.summary || session.first_message || t("sessionLogs");
}

onMount(() => {
	loadSessions();
	// The history list is fetched from the server, not pushed over the chat
	// socket. Refresh periodically and when the user returns to this tab so
	// sessions created/updated elsewhere do not remain stale indefinitely.
	const refreshWhenVisible = () => {
		if (!document.hidden) loadSessions();
	};
	const refreshTimer = setInterval(refreshWhenVisible, 30_000);
	document.addEventListener("visibilitychange", refreshWhenVisible);
	window.addEventListener("focus", refreshWhenVisible);
	return () => {
		clearTimeout(searchTimer);
		clearInterval(refreshTimer);
		document.removeEventListener("visibilitychange", refreshWhenVisible);
		window.removeEventListener("focus", refreshWhenVisible);
		++requestSequence;
	};
});
</script>

<aside class="sidebar" aria-label="Navigation">
  <div class="sidebar-header">
    <div class="brand-mark">U</div>
    <div class="brand-copy">
      <div class="brand-name">UAGENT</div>
      <div class="brand-subtitle">AI workspace</div>
    </div>
    <button class="icon-button mobile-only" onclick={() => onClose?.()} aria-label="Close navigation">×</button>
  </div>

  <button class="new-session" onclick={newSession}>
    <span class="new-session-icon">+</span>
    <span>{t('newSession', '新しいセッション')}</span>
  </button>

  <div class="section-heading">
    <span>{t('sessionHistory', '過去のセッション')}</span>
    <button class="refresh-button" onclick={loadSessions} disabled={loading} aria-label="Refresh sessions">↻</button>
  </div>
  <label class="search-box">
    <span aria-hidden="true">⌕</span>
    <input bind:value={query} oninput={scheduleSearch} type="search" placeholder={t('searchSessions', 'セッションを検索')} aria-label={t('searchSessions', 'セッションを検索')} />
  </label>

  <div class="session-list">
    {#if loading && !sessions.length}
      <div class="empty-state">{t('loading')}</div>
    {:else if error}
      <div class="empty-state error">{error}</div>
    {:else if filteredSessions.length}
      {#each filteredSessions as session}
        <button class="session-item" class:active={session.room_id === roomId} onclick={() => openSession(session)} title={sessionTitle(session)}>
          <span class="session-dot"></span>
          <span class="session-body">
            <span class="session-name">{sessionTitle(session)}</span>
            <span class="session-meta">{[session.project, formatTime(session.mtime)].filter(Boolean).join(' · ')}</span>
          </span>
        </button>
      {/each}
    {:else}
      <div class="empty-state">{t('noSessions')}</div>
    {/if}
  </div>

  <div class="sidebar-footer">
    <button class="footer-action" onclick={() => onOpenPanel?.('settings')}>
      <span class="footer-icon">⚙</span><span>{t('settings')}</span>
    </button>
    <button class="footer-action" onclick={() => onOpenPanel?.('auto')}>
      <span class="footer-icon">⌁</span><span>{t('tabAuto')}</span>
    </button>
    <button class="footer-action" onclick={() => onOpenPanel?.('logs')}>
      <span class="footer-icon">▤</span><span>{t('tabLogs')}</span>
    </button>
    <button class="footer-action" onclick={() => onOpenPanel?.('mem')}>
      <span class="footer-icon">◆</span><span>{t('tabMemory')}</span>
    </button>
    <button class="footer-action" onclick={() => onOpenPanel?.('profile')}>
      <span class="footer-icon">◎</span><span>{t('tabProfile')}</span>
    </button>
    <div class="room-label">ROOM <span>{roomId}</span></div>
  </div>
</aside>

<style>
  .sidebar { width: 300px; height: 100%; flex: 0 0 300px; display: flex; flex-direction: column; padding: 15px 14px 14px; background: var(--bg-surface); border-right: 1px solid var(--border-color); color: var(--text-primary); }
  .sidebar-header { display: flex; align-items: center; gap: 10px; padding: 3px 8px 16px; }
  .brand-mark { width: 32px; height: 32px; display: grid; place-items: center; border-radius: 10px; color: white; font-weight: 800; background: linear-gradient(135deg, var(--accent), #8b5cf6); }
  .brand-name { font-size: 14px; font-weight: 800; letter-spacing: .08em; }
  .brand-subtitle { color: var(--text-tertiary); font-size: 10px; margin-top: 1px; }
  .brand-copy { flex: 1; }
  .icon-button { border: 0; background: transparent; color: var(--text-secondary); font-size: 24px; cursor: pointer; }
  .new-session { width: 100%; display: flex; align-items: center; gap: 10px; padding: 12px 14px; border: 1px solid var(--accent); border-radius: 12px; color: var(--accent); background: var(--accent-subtle); font-size: 13px; font-weight: 700; cursor: pointer; transition: filter var(--transition), transform var(--transition); }
  .new-session:hover { filter: brightness(1.08); }
  .new-session:active { transform: scale(.98); }
  .new-session-icon { font-size: 20px; line-height: 14px; font-weight: 400; }
  .section-heading { display: flex; justify-content: space-between; align-items: center; padding: 20px 8px 9px; color: var(--text-secondary); font-size: 12px; font-weight: 700; }
  .refresh-button { display: grid; place-items: center; width: 30px; height: 30px; border: 0; border-radius: 8px; color: var(--text-secondary); background: transparent; font-size: 19px; cursor: pointer; }
  .refresh-button:hover { background: var(--bg-surface-hover); }
  .refresh-button:disabled { opacity: .4; }
  .search-box { display: flex; align-items: center; gap: 7px; margin: 0 6px 8px; padding: 10px 12px; border: 1px solid var(--border-color); border-radius: 10px; color: var(--text-tertiary); background: var(--bg-surface-alt); }
  .search-box:focus-within { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-subtle); }
  .search-box input { width: 100%; min-width: 0; border: 0; outline: 0; color: var(--text-primary); background: transparent; font-size: 13px; }
  .search-box input::placeholder { color: var(--text-tertiary); }
  .session-list { min-height: 0; flex: 1; overflow-y: auto; padding: 2px 3px 2px 0; }
  .session-item { width: 100%; display: flex; gap: 10px; align-items: flex-start; padding: 11px 9px; border: 1px solid transparent; border-radius: 10px; text-align: left; color: var(--text-primary); background: transparent; cursor: pointer; transition: background var(--transition), border-color var(--transition); }
  .session-item:hover, .session-item.active { background: var(--bg-surface-hover); border-color: var(--border-color); }
  .session-item:focus-visible, .footer-action:focus-visible, .new-session:focus-visible, .refresh-button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .session-dot { width: 6px; height: 6px; flex: 0 0 6px; margin-top: 6px; border-radius: 50%; background: var(--text-tertiary); }
  .session-item.active .session-dot { background: var(--accent); box-shadow: 0 0 0 3px var(--accent-subtle); }
  .session-body { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 5px; }
  .session-name { display: -webkit-box; overflow: hidden; font-size: 13px; line-height: 1.4; font-weight: 600; overflow-wrap: anywhere; white-space: normal; -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
  .session-meta { overflow: hidden; color: var(--text-tertiary); font-size: 11px; text-overflow: ellipsis; white-space: nowrap; }
  .empty-state { padding: 20px 8px; color: var(--text-tertiary); font-size: 11px; text-align: center; }
  .empty-state.error { color: var(--status-busy); }
  .sidebar-footer { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px; padding-top: 12px; border-top: 1px solid var(--border-color); }
  .footer-action { min-width: 0; width: 100%; display: flex; gap: 8px; align-items: center; padding: 9px 10px; border: 1px solid var(--border-color); border-radius: 9px; color: var(--text-secondary); background: var(--bg-surface-alt); font-size: 12px; font-weight: 600; text-align: left; cursor: pointer; }
  .footer-action:first-child { grid-column: 1 / -1; }
  .footer-action:hover { color: var(--text-primary); background: var(--bg-surface-hover); }
  .footer-icon { width: 18px; flex: 0 0 18px; color: var(--accent); text-align: center; }
  .room-label { grid-column: 1 / -1; min-width: 0; display: flex; align-items: center; gap: 8px; padding: 8px 4px 0; color: var(--text-tertiary); font: 10px/1.4 'JetBrains Mono', monospace; }
  .room-label::before { content: '●'; color: var(--accent); font-size: 9px; }
  .room-label span { min-width: 0; overflow: hidden; color: var(--text-secondary); text-overflow: ellipsis; white-space: nowrap; }
  .mobile-only { display: none; }
  @media (max-width: 768px) {
    .sidebar { position: fixed; inset: 0 auto 0 0; z-index: 40; width: min(300px, 86vw); box-shadow: var(--shadow-lg); }
    .mobile-only { display: block; }
  }
</style>
