// DOM + fetch API; textContent (never innerHTML with user data) prevents XSS.
document.getElementById("login").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const r = await fetch("/api/login", { method: "POST", credentials: "same-origin" });
  const me = await (await fetch("/api/me", { credentials: "same-origin" })).json();
  document.getElementById("msg").textContent = r.ok ? (me.user ?? "مهمان") : "خطا";
});
