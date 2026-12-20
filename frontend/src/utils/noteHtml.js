import DOMPurify from 'dompurify';

// The notes editor supports text formatting and links, no embedded media.
export function cleanNoteHtml(html) {
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: ['p', 'div', 'br', 'span', 'strong', 'b', 'em', 'i', 'u', 's', 'del',
      'strike', 'code', 'pre', 'blockquote', 'h1', 'h2', 'h3', 'ol', 'ul', 'li', 'a', 'sub', 'sup'],
    ALLOWED_ATTR: ['href', 'title', 'start', 'value', 'dir'],
  });
}
