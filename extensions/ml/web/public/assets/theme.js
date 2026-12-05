// The saved theme before the first paint, so a light page never flashes dark: a plain script without defer, loaded
// from a file because the Content Security Policy blocks inline scripts. src/theme.ts makes later changes the same way.
(function () {
  var theme = "dark";
  try {
    if (localStorage.getItem("iceberg-theme") === "light") theme = "light";
  } catch (e) {
    // Storage can be blocked: dark, the default.
  }
  var root = document.documentElement;
  root.dataset.theme = theme;
  root.classList.toggle("dark", theme === "dark"); // CopilotKit's dark variant
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", theme === "light" ? "#f5f5f5" : "#000000");
})();
