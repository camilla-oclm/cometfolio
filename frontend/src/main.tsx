import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
import ErrorBoundary from "./components/ErrorBoundary";
import "./styles.css";
import "./cashLedger.css";
import "./comfort.css";
import "./income.css";
import "./insight.css";
import "./tax.css";
import "./holding.css";
import "./folds.css";
import "./news.css";
import "./calendar.css";
import "./phone.css"; // last: the phone layout overrides the rest
import { installTableFade } from "./tableFade";
import { installTheme } from "./theme";

installTheme();
installTableFade();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </ErrorBoundary>
  </React.StrictMode>,
);
