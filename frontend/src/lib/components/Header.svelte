<script>
  import { t } from '../../lib/i18n.svelte.js';
  import { getStatus, getCurrentTool, getRoomId, getLogOpen, toggleLogPanel } from '../../lib/stores.svelte.js';

  let { onToggleSidebar } = $props();
  let status = $derived(getStatus());
  let currentTool = $derived(getCurrentTool());
  let logOpen = $derived(getLogOpen());
  let dark = $state(document.documentElement.classList.contains('dark'));

  function toggleDark() {
    dark = !dark;
    document.documentElement.classList.toggle('dark', dark);
    try { localStorage.setItem('uag-theme', dark ? 'dark' : 'light'); } catch (_) {}
  }

  $effect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = (e) => {
      const saved = (() => { try { return localStorage.getItem('uag-theme'); } catch(_) { return null; } })();
      if (!saved) {
        dark = e.matches;
        document.documentElement.classList.toggle('dark', dark);
      }
    };
    mq.addEventListener('change', handler);
    return () => mq.removeEventListener('change', handler);
  });
</script>

<div class="header rounded-xl px-5 py-3 flex items-center justify-between gap-3 shrink-0" style="background:var(--bg-surface);border:1px solid var(--border-color);box-shadow:var(--shadow-sm);">
  <button onclick={onToggleSidebar} class="mobile-menu w-9 h-9 rounded-xl items-center justify-center cursor-pointer border" style="background:transparent;border-color:var(--border-color);color:var(--text-secondary);" title={t('menu')} aria-label={t('menu')}>☰</button>
  <div class="flex items-center gap-3 min-w-0">
    <img src="/static/uag-logo.svg" alt="uag - Universal AI Gateway" class="h-10 w-auto rounded-lg shrink-0" />
    <h1 class="text-lg font-bold tracking-tight shrink-0" style="background:linear-gradient(135deg, var(--accent), #8b5cf6);-webkit-background-clip:text;-webkit-text-fill-color:transparent;">{t('title')}</h1>
    <span class="text-xs font-mono hidden sm:inline truncate" style="color:var(--text-tertiary);">{getRoomId()}</span>
    <span class="text-xs font-mono ml-2 px-1.5 py-0.5 rounded" style="color:var(--accent);background:var(--accent-subtle);">{status.workdir ? `workdir: ${status.workdir}` : ''}</span>
  </div>
  <div class="flex items-center gap-2 shrink-0">
    <span class="text-xs font-semibold px-2 py-0.5 rounded-full truncate" class:status-idle={!status.busy} class:status-busy={status.busy} style="max-width:clamp(7rem,24vw,18rem);background:{status.busy ? 'rgba(239,68,68,0.1)' : 'rgba(16,185,129,0.1)'};" title={status.busy && status.label !== 'WAIT' && currentTool ? currentTool : status.label}>{status.busy && status.label !== 'WAIT' && currentTool ? `${currentTool} · ${t('toolRunning')}` : status.label}</span>
    <button onclick={toggleLogPanel} class="h-9 px-2.5 rounded-xl flex items-center justify-center cursor-pointer border font-mono text-sm" style="background:{logOpen ? 'var(--accent-subtle)' : 'transparent'};border-color:var(--border-color);color:{logOpen ? 'var(--accent)' : 'var(--text-secondary)'};" title={t('tabLogs')} aria-label={t('tabLogs')}>&gt;_</button>
    <button onclick={toggleDark} class="w-9 h-9 rounded-xl flex items-center justify-center cursor-pointer border" style="background:transparent;border-color:var(--border-color);color:var(--text-secondary);" title={t('darkMode')}>{dark ? '☀️' : '🌙'}</button>
  </div>
</div>

<style>
  .mobile-menu { display: none; }
  @media (max-width: 768px) {
    .mobile-menu { display: flex; }
    .header { padding-left: .65rem; padding-right: .65rem; }
  }
</style>
