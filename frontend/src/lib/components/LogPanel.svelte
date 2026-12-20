<script>
  import { t } from '../i18n.svelte.js';
  import { getLogLines, getLogOpen, clearLogLines, setLogOpen } from '../stores.svelte.js';

  let lines = $derived(getLogLines());
  let open = $derived(getLogOpen());
  let box;
  let followLatest = true;

  function handleLogScroll() {
    if (!box) return;
    const distance = box.scrollHeight - box.scrollTop - box.clientHeight;
    const bottomThreshold = 80;
    followLatest = distance <= bottomThreshold;
  }

  $effect(() => {
    // Access lines so the effect re-runs when new log lines arrive.
    void lines.length;
    if (open && followLatest && box) box.scrollTop = box.scrollHeight;
  });
</script>

{#if open}
  <div class="log-panel rounded-xl shrink-0" style="background:var(--bg-surface);border:1px solid var(--border-color);box-shadow:var(--shadow-sm);">
    <div class="flex items-center justify-between px-3 py-1.5" style="border-bottom:1px solid var(--border-color);">
      <span class="text-xs font-semibold" style="color:var(--text-secondary);">{t('tabLogs')}</span>
      <div class="flex items-center gap-1">
        <button onclick={clearLogLines} class="text-xs px-2 py-0.5 rounded cursor-pointer" style="color:var(--text-secondary);background:transparent;border:1px solid var(--border-color);">{t('clear')}</button>
        <button onclick={() => setLogOpen(false)} class="text-xs px-2 py-0.5 rounded cursor-pointer" style="color:var(--text-secondary);background:transparent;border:1px solid var(--border-color);">{t('close')}</button>
      </div>
    </div>
    <div bind:this={box} onscroll={handleLogScroll} class="log-body px-3 py-2 overflow-y-auto" style="max-height:32vh;">
      {#each lines as line}
        <div class="log-line">{line}</div>
      {/each}
    </div>
  </div>
{/if}

<style>
  .log-body {
    font-family: 'JetBrains Mono', Consolas, Menlo, Monaco, monospace;
    font-size: 0.72rem;
    line-height: 1.45;
    color: var(--text-primary);
  }
  .log-line {
    white-space: pre-wrap;
    word-break: break-all;
  }
</style>
