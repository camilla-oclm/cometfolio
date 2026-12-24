/** A web address from outside the app (a news feed, a report) as a link's
 * href: http and https only. Anything else (javascript:, data:, a broken
 * value) gives undefined, and the link stays plain text. */
export function safeHref(url: string | null | undefined): string | undefined {
  return url && /^https?:\/\//i.test(url) ? url : undefined;
}
