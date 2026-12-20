// Minimal ambient typing for chrome runtime messaging (no @types/chrome dep required).
declare const chrome: {
  runtime: {
    onMessage: {
      addListener: (
        cb: (
          message: { type?: string },
          sender: unknown,
          sendResponse: (response: { text: string; source: 'selection' | 'page' }) => void,
        ) => boolean | void,
      ) => void
    }
  }
}

const MAX_JD_CHARS = 6000

function extractJobText(): { text: string; source: 'selection' | 'page' } {
  const selection = window.getSelection()?.toString().trim() ?? ''
  if (selection.length > 20) {
    return { text: selection.slice(0, MAX_JD_CHARS), source: 'selection' }
  }

  // Prefer main/article content when available, otherwise fall back to body text.
  const root =
    document.querySelector('main') ||
    document.querySelector('article') ||
    document.body

  const raw = (root?.textContent ?? '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, MAX_JD_CHARS)

  return { text: raw, source: 'page' }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === 'GET_PAGE_TEXT') {
    sendResponse(extractJobText())
  }
})
