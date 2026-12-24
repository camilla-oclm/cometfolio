// The sidebar's pages, which are also the phone's More drawer (the sidebar
// slides in over the page there). Kept out of App.tsx so a test can read it
// without loading the app shell.

export interface NavItem {
  to: string;
  label: string;
  icon: string;
}

/* The drawer's pages, grouped (2026-09-09 mobile review, F28): the book you
 * hold, the desk that reads it, the plan, and the knobs. Alerts live on the
 * Watchlist page since the same review (D2); Research is reached from every
 * ticker and stays here for the arbitrary-symbol case. */
export const NAV_GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: "Book",
    items: [
      { to: "/dashboard", label: "Dashboard", icon: "dashboard" },
      { to: "/portfolio", label: "Portfolio", icon: "portfolio" },
      { to: "/watchlist", label: "Watchlist", icon: "watchlist" },
    ],
  },
  {
    label: "Desk",
    items: [
      { to: "/advisor", label: "Advisor", icon: "advisor" },
      { to: "/news", label: "News", icon: "news" },
      { to: "/calendar", label: "Calendar", icon: "calendar" },
      { to: "/research", label: "Research", icon: "research" },
    ],
  },
  {
    label: "Plan",
    items: [
      { to: "/risk", label: "Risk", icon: "risk" },
      { to: "/goal", label: "Goal", icon: "goal" },
      { to: "/tax", label: "Tax", icon: "tax" },
    ],
  },
  { label: "", items: [{ to: "/settings", label: "Settings", icon: "settings" }] },
];

export const NAV: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);

/** The page's name for the tab title and the phone's top bar. */
export function pageLabel(pathname: string): string | undefined {
  if (pathname.startsWith("/welcome")) return "Welcome"; // not in the menu
  return NAV.find((n) => pathname.startsWith(n.to))?.label;
}

/** A new book's front door is the welcome page; every other page stays reachable. */
export function opensOnWelcome(welcome: boolean, pathname: string): boolean {
  return welcome && (pathname === "/" || pathname === "/dashboard");
}
