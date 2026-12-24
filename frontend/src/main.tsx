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
import "./welcome.css";
import "./phone.css"; // the phone layout overrides the rest
import "./look.css"; // last: the look (font, surfaces, density) over all of it
import { installTableFade } from "./tableFade";
import { installTheme } from "./theme";

// Asked for before the first paint: a chart is a canvas and is not redrawn when a font arrives late.
void document.fonts?.load("semi-condensed 12px 'Archivo Variable'");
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
