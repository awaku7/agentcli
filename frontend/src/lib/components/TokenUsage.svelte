<script>
  import { getTokenUsage } from '../../lib/stores.svelte.js';

  let usage = $derived(getTokenUsage());
</script>

{#if usage.text}
  <div class="token-usage font-mono text-xs shrink-0" title={usage.text}>
    <span class="full">{usage.text}</span>
    <span class="short">{usage.short}</span>
  </div>
{/if}

<style>
  .token-usage { color: var(--text-tertiary); padding: 0 .25rem; margin-top: -.25rem; }
  .short { display: none; }
  @media (max-width: 768px) {
    .full { display: none; }
    .short { display: inline; }
  }
</style>
