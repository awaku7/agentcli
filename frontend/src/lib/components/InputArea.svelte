<script>
  import { untrack } from 'svelte';
  import { t } from '../../lib/i18n.svelte.js';
  import {
    getStatus, getInputHistory, getReturnedText, clearReturnedText,
  } from '../../lib/stores.svelte.js';

  let { onSend, onInterrupt, pendingAttachments = [] } = $props();

  let text = $state('');
  let histIdx = $state(-1);
  let status = $derived(getStatus());
  let inputHistory = $derived(getInputHistory());
  let isBusy = $derived(status.busy);
  let returnedText = $derived(getReturnedText());

  // A waiting message comes back for editing, in front of what is typed already.
  $effect(() => {
    if (!returnedText) return;
    const typed = untrack(() => text);
    text = typed.trim() ? `${returnedText}\n${typed}` : returnedText;
    clearReturnedText();
  });

  function handleKeydown(e) {
    if (e.key === 'Enter' && e.ctrlKey) { e.preventDefault(); send(); return; }
    if (e.key === 'ArrowUp' && e.ctrlKey && inputHistory.length) {
      e.preventDefault();
      histIdx = histIdx <= 0 ? inputHistory.length - 1 : histIdx - 1;
      text = inputHistory[histIdx] || '';
      return;
    }
    if (e.key === 'ArrowDown' && e.ctrlKey && inputHistory.length) {
      e.preventDefault();
      histIdx = histIdx >= inputHistory.length - 1 ? inputHistory.length : histIdx + 1;
      text = inputHistory[histIdx] || '';
    }
  }

  function send() {
    const message = text.trim();
    if (!message) return;
    // Chat input always sends user_input, even when the message starts with ':'.
    if (onSend(message, pendingAttachments) === false) return;
    text = '';
    histIdx = inputHistory.length;
  }
</script>

<div class="relative flex gap-2 shrink-0">
  <textarea
    bind:value={text}
    onkeydown={handleKeydown}
    rows="2"
    class="flex-grow p-3 border-0 rounded-xl shadow-sm resize-none focus:outline-none transition font-medium"
    style="background:var(--bg-surface);color:var(--text-primary);box-shadow:inset 0 2px 4px rgba(0,0,0,0.04), 0 0 0 1px var(--border-color);font-size:13.5px;line-height:1.5;"
    placeholder={t('inputPlaceholder')}
  ></textarea>
  {#if isBusy}
    <button
      onclick={onInterrupt}
      disabled={status.label === 'QUEUED'}
      class="px-5 py-2 rounded-xl font-bold text-white shadow-sm transition hover:brightness-110 active:scale-[0.97] disabled:opacity-40 disabled:cursor-not-allowed flex items-center gap-1.5"
      style="background:linear-gradient(135deg, #ef4444, #dc2626);"
    >⬛ {t('stop')}</button>
  {/if}
  <button
    onclick={send}
    disabled={!text.trim()}
    class="px-6 py-2 rounded-xl font-bold text-white shadow-sm transition hover:brightness-110 active:scale-[0.97] disabled:opacity-40 disabled:cursor-not-allowed flex items-center gap-1.5"
    style="background:linear-gradient(135deg, var(--accent), #8b5cf6);"
  >{t('send')} →</button>
</div>
