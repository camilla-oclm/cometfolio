import { lazy } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router";

// Pages are lazy-loaded: each is its own chunk, so a visit parses only the
// shell plus the page it lands on — and only chart pages ever pull the
// echarts vendor chunk at all.
const Dashboard = lazy(() => import("./pages/Dashboard"));
const Portfolio = lazy(() => import("./pages/Portfolio"));
const Watchlist = lazy(() => import("./pages/Watchlist"));
const Research = lazy(() => import("./pages/Research"));
const News = lazy(() => import("./pages/News"));
const CalendarPage = lazy(() => import("./pages/CalendarPage"));
const Advisor = lazy(() => import("./pages/Advisor"));
const Risk = lazy(() => import("./pages/Risk"));
const Goal = lazy(() => import("./pages/Goal"));
const Tax = lazy(() => import("./pages/Tax"));
const Welcome = lazy(() => import("./pages/Welcome"));
const SettingsPage = lazy(() => import("./pages/SettingsPage"));

/** Redirect old /analysis and /insights URLs, keeping ?ticker=… intact. */
function RedirectToResearch() {
  const location = useLocation();
  return <Navigate to={{ pathname: "/research", search: location.search }} replace />;
}

/** Every route of the app (split out of App so a test can mount it). */
export default function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/dashboard" replace />} />
      <Route path="/dashboard" element={<Dashboard />} />
      <Route path="/portfolio" element={<Portfolio />} />
      <Route path="/watchlist" element={<Watchlist />} />
      {/* Alerts moved onto the Watchlist page (2026-09-09, D2). */}
      <Route path="/alerts" element={<Navigate to="/watchlist" replace />} />
      <Route path="/research" element={<Research />} />
      <Route path="/news" element={<News />} />
      <Route path="/calendar" element={<CalendarPage />} />
      <Route path="/advisor" element={<Advisor />} />
      <Route path="/risk" element={<Risk />} />
      <Route path="/goal" element={<Goal />} />
      <Route path="/tax" element={<Tax />} />
      <Route path="/welcome" element={<Welcome />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route path="/analysis" element={<RedirectToResearch />} />
      <Route path="/insights" element={<RedirectToResearch />} />
      {/* No page here: back to the dashboard instead of a blank main. */}
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
