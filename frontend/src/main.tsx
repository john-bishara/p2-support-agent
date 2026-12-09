import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { makeApi } from "./lib/api";
import "./styles.css";

const api = makeApi();
const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");

createRoot(root).render(
  <StrictMode>
    <App api={api} location={window.location} />
  </StrictMode>,
);
