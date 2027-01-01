<script>
  // Messages sent during a response, until they are used.
  import { t } from '../../lib/i18n.svelte.js';
  import {
    getPendingMessages, getStatus, sendInterrupt, withdrawPendingMessage,
  } from '../../lib/stores.svelte.js';

  let pending = $derived(getPendingMessages());
  let status = $derived(getStatus());

  function line(message) {
    const text = [message.text, ...message.files].filter(Boolean).join(' ');
    return t(message.joins ? 'messageJoins' : 'messageNextTurn').replace('{text}', () => text);
  }
</script>

{#if pending.length}
  <div class="flex flex-col gap-1 shrink-0" role="status">
    {#each pending as message (message.id)}
      <div
        class="flex items-center gap-2 px-3 py-1 rounded-lg text-xs"
        style="background:var(--bg-surface);color:var(--text-primary);border:1px solid var(--border-color);"
      >
        <span class="flex-grow min-w-0 truncate" title={message.text}>{line(message)}</span>
        {#if status.busy && status.label !== 'QUEUED'}
          <button class="pending-action" onclick={sendInterrupt}>{t('stopAndSendNow')}</button>
        {/if}
        {#if message.joins}
          <button class="pending-action" onclick={() => withdrawPendingMessage(message.id, false)}>{t('nextTurn')}</button>
        {/if}
        <button class="pending-action" onclick={() => withdrawPendingMessage(message.id, true)}>{t('edit')}</button>
      </div>
    {/each}
  </div>
{/if}

<style>
  .pending-action { color: var(--accent); font-weight: 600; white-space: nowrap; }
  .pending-action:hover { text-decoration: underline; }
</style>
