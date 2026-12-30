/** The sign-in screen, which covers the page until somebody has signed in. */
import { api } from "./api.js";
import { $ } from "./dom.js";
import { toast } from "./ui.js";

const PROBLEMS = {
  cancelled: "The sign-in was cancelled.",
  expired: "The sign-in took too long or was started twice. Please try again.",
  drive_not_allowed: "Google Drive was not allowed. The app keeps your stock and bills there, in a folder of its own, and cannot see your other files. "
    + "Please try again and tick the box for Google Drive.",
  no_email: "Google did not confirm an email address for this account. Please use another account.",
  google_unreachable: "Google cannot be reached at the moment. Please try again.",
};

/** The user who is signed in, or null after showing the sign-in screen. */
export async function signIn() {
  const status = await api("/api/auth/status");
  const address = new URL(location.href);
  const reason = address.searchParams.get("auth_error");
  const problem = reason ? PROBLEMS[reason] ?? "Google reported an error. Please try again." : "";
  if (reason) { // reloading the page must not show it again
    address.searchParams.delete("auth_error");
    history.replaceState(null, "", address);
  }
  if (status.authenticated) {
    if (problem) toast(problem, true);
    return status.user;
  }
  $("btnGoogle").hidden = !status.google_oauth_enabled;
  $("btnGoogle").href = `/api/auth/google/start?next=${location.pathname}`;
  $("signInProblem").textContent = status.setup_problem || problem;
  $("signInProblem").hidden = !$("signInProblem").textContent;
  $("signIn").hidden = false;
  return null;
}

/** The session has ended while the page was open. What has been typed into the forms is kept as a draft. */
document.addEventListener("signed-out", () => {
  $("signIn").hidden = false;
});
