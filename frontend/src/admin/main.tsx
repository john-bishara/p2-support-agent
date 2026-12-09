import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ApproverApp } from "./ApproverApp";
import { makeApproverApi } from "./approverApi";
import "../styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("admin.html has no #root element");

createRoot(root).render(
  <StrictMode>
    <ApproverApp api={makeApproverApi()} />
  </StrictMode>,
);
