<script>
  import { extractHtmlFromText, formatMessageBody, normalizeToolMessage, unwrapExternalContent, isToolResultEnvelope, toolEnvelopeBodyText, escapeHtml } from '../../lib/utils.js';
  import { setArtifactHtml } from '../../lib/stores.svelte.js';
  import { t } from '../../lib/i18n.svelte.js';

  let { msg, roomId = '' } = $props();
  
  let role = $derived(String(msg.role || '').toLowerCase());
  let content = $derived(String(msg.content || ''));
  let name = $derived(String(msg.name || ''));

  let reasoningContent = $derived(msg.reasoning_content ? String(msg.reasoning_content) : '');
  // Reasoning stays folded behind a one-line summary (label + line
  // count), mirroring the CLI; a click expands the full text.
  let reasoningLineCount = $derived.by(() => {
    if (!reasoningContent) return 0;
    const lines = reasoningContent.split('\n');
    if (lines.length && lines[lines.length - 1] === '') lines.pop();
    return lines.length;
  });
  let displayContent = $derived(role === 'tool' ? normalizeToolMessage(msg) : content);

  // Tool messages carry the masked trace text (action line, warnings,
  // argument tier) and the full result text in content. Show short plain
  // text in full; put longer or JSON content behind a <details> summary
  // instead of crushing it to one line. Never render the raw call
  // arguments attached to assistant messages here: they are unmasked.
  function parseToolJson(text) {
    if (!text.startsWith('{') && !text.startsWith('[')) return null;
    try {
      const parsed = JSON.parse(text);
      return parsed && typeof parsed === 'object' ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  let toolSummary = $derived(role === 'tool' ? displayContent : '');
  // External-data results arrive fenced between external-content
  // markers; unwrap before any display decision so neither the fence
  // nor the raw result envelope is what the user reads.
  let toolFullText = $derived(unwrapExternalContent(content).trim());
  let toolParsed = $derived(role === 'tool' ? parseToolJson(toolFullText) : null);
  let toolFullDisplay = $derived.by(() => {
    if (!toolParsed) return toolFullText;
    if (isToolResultEnvelope(toolParsed)) return toolEnvelopeBodyText(toolParsed);
    return JSON.stringify(toolParsed, null, 2);
  });
  let toolShowFull = $derived(
    role === 'tool' &&
      !toolParsed &&
      toolFullText.length <= 1200 &&
      toolFullText.split('\n').length <= 12
  );
  let toolExpandable = $derived(
    role === 'tool' &&
      !toolShowFull &&
      toolFullText !== toolSummary &&
      // Parsed JSON always expands: a short JSON body can be shorter
      // than its generated summary (e.g. {"error":"x"} vs
      // "cmd_exec_json: result") and would otherwise be inaccessible.
      (!!toolParsed || toolFullText.length > toolSummary.length)
  );
  // Result messages (msg.tool_result) color their summary line by the
  // envelope outcome and append the elapsed time for calls >= 1s,
  // mirroring the CLI. Trace messages carry neither field and render
  // exactly as before.
  let toolResultColor = $derived(
    role === 'tool' && msg.tool_result === true
      ? msg.tool_ok === true
        ? '#22c55e'
        : msg.tool_ok === false
          ? '#ef4444'
          : ''
      : ''
  );
  let toolElapsedSuffix = $derived(
    role === 'tool' &&
      typeof msg.tool_elapsed_seconds === 'number' &&
      msg.tool_elapsed_seconds >= 1
      ? ` · ${msg.tool_elapsed_seconds.toFixed(1)}s`
      : ''
  );
  let toolLineStyle = $derived(
    `font-size:11.5px;${toolResultColor ? `color:${toolResultColor};` : ''}`
  );
  let formattedHtml = $derived(role === 'assistant' ? formatMessageBody(displayContent) : escapeHtml(displayContent));
  let artifactHtml = $derived(role === 'assistant' ? extractHtmlFromText(displayContent) : '');

  function openPreview() { if (artifactHtml) setArtifactHtml(artifactHtml); }

  // Attachment images open in an in-page overlay. The enriched src is
  // usually a data: URL, and browsers block window.open() navigation to
  // data: URLs, so the previous new-tab click silently did nothing.
  let enlarged = $state(null);
  function closeEnlargedOnKey(e) { if (e.key === 'Escape') enlarged = null; }
</script>

{#if role !== 'system' && (role !== 'assistant' || displayContent.trim())}
  <div
    class="p-3 rounded-xl shadow-sm msg-anim"
    class:role-user={role === 'user'}
    class:role-assistant={role === 'assistant'}
    class:role-tool={role === 'tool'}
  >
    {#if role === 'user'}
      <div class="text-xs font-semibold mb-1 opacity-80">{t('you')}</div>
      <pre class="whitespace-pre-wrap font-medium" style="font-size:13.5px;line-height:1.6;">{displayContent}</pre>
    {:else if role === 'assistant'}
      <div class="text-xs font-semibold mb-2 flex items-center gap-1.5" style="color:var(--accent);">
        <span style="width:6px;height:6px;border-radius:50%;background:var(--accent);display:inline-block;"></span>
        {t('uagent')}
      </div>
      {#if reasoningContent}
        <details class="mb-2">
          <summary class="font-mono text-xs cursor-pointer" style="opacity:0.55;">{t('reasoning')} ({reasoningLineCount})</summary>
          <pre class="whitespace-pre-wrap font-mono text-xs mt-1" style="opacity:0.55;">{reasoningContent}</pre>
        </details>
      {/if}
      <div class="text-sm leading-relaxed whitespace-pre-wrap font-mono">{@html formattedHtml}</div>
      {#if artifactHtml}
        <button
          onclick={openPreview}
          class="mt-2 px-3 py-1.5 rounded-lg text-xs font-bold text-white shadow-sm transition hover:brightness-110 active:scale-[0.97] flex items-center gap-1"
          style="background:linear-gradient(135deg, var(--accent), #8b5cf6);"
        >✨ Preview</button>
      {/if}
    {:else if role === 'tool'}
      {#if toolShowFull}
        <pre class="whitespace-pre-wrap font-mono" style={toolLineStyle}>{toolFullText}{toolElapsedSuffix}</pre>
      {:else if toolExpandable}
        <details>
          <summary class="whitespace-pre-wrap font-mono cursor-pointer" style={toolLineStyle}>{toolSummary}{toolElapsedSuffix}</summary>
          <pre class="whitespace-pre-wrap font-mono mt-1" style="font-size:11.5px;">{toolFullDisplay}</pre>
        </details>
      {:else}
        <pre class="whitespace-pre-wrap font-mono" style={toolLineStyle}>{displayContent}{toolElapsedSuffix}</pre>
      {/if}
      {#if msg.attachments?.length}
        <div class="mt-2 flex flex-wrap gap-2">
          {#each msg.attachments as att}
            {@const src = att.data_url || att.url || ''}
            {@const label = att.name || 'file'}
            {#if src && (att.mime?.startsWith('image/') || att.type?.startsWith('image/') || att.type === 'image' || /\.(png|jpe?g|gif|webp)$/i.test(label))}
              <button
                type="button"
                class="p-0 border-0 bg-transparent cursor-pointer"
                aria-label={att.name || t('openImage')}
                onclick={() => (enlarged = { src, name: att.name || 'image' })}
              >
                <img
                  src={src}
                  alt={att.name || 'image'}
                  class="max-w-[200px] max-h-[140px] rounded-lg border transition hover:opacity-90"
                  style="border-color:var(--border-color);"
                />
              </button>
            {:else if src && (att.mime?.startsWith('audio/') || att.type?.startsWith('audio/') || att.type === 'audio' || /\.(mp3|wav|ogg)$/i.test(label))}
              <audio controls preload="none" class="w-[200px]" src={src}></audio>
            {:else if src}
              <a
                href={src}
                download={label}
                target="_blank"
                rel="noreferrer"
                class="text-xs px-2 py-1 rounded underline hover:brightness-110"
                style="color:var(--accent);background:var(--bg-surface-alt);"
              >
                {label} · {t('download', 'Download')}
              </a>
            {:else}
              <span
                class="text-xs px-2 py-1 rounded"
                style="color:var(--text-secondary);background:var(--bg-surface-alt);"
              >
                {label}
              </span>
            {/if}
          {/each}
        </div>
      {/if}
    {/if}
  </div>
  {#if enlarged}
    <!-- svelte-ignore a11y_click_events_have_key_events a11y_no_static_element_interactions -->
    <div
      class="fixed inset-0 z-50 flex items-center justify-center"
      style="background:rgba(0,0,0,0.85);"
      role="button"
      tabindex="-1"
      aria-label={t('closeEnlargedImage')}
      onclick={() => (enlarged = null)}
    >
      <img src={enlarged.src} alt={enlarged.name} class="max-w-[95vw] max-h-[95vh] object-contain rounded-lg" />
      <span class="absolute top-3 right-4 text-white text-2xl font-bold leading-none select-none">×</span>
      <a
        href={enlarged.src}
        download={enlarged.name}
        class="absolute bottom-4 right-4 px-3 py-1.5 rounded-lg text-xs font-bold text-white shadow-sm transition hover:brightness-110"
        style="background:var(--accent);"
        onclick={(e) => e.stopPropagation()}
      >{t('download', 'Download')}</a>
    </div>
  {/if}
{/if}

<svelte:window onkeydown={closeEnlargedOnKey} />
