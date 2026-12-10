(() => {
  const root = document.documentElement;
  const readPreference = (key, fallback) => {
    try {
      return localStorage.getItem(key) || fallback;
    } catch {
      return fallback;
    }
  };
  const supportedThemes = ["default", "tokyonight", "gruvbox", "ravelry", "miasma", "zen", "rose-pine", "everforest", "newspaper"];
  const mode = readPreference("records-color-mode", "dark");
  const theme = readPreference("records-theme", "default");
  root.dataset.theme = supportedThemes.includes(theme) ? theme : "default";
  root.dataset.colorMode = mode === "light" ? "light" : "dark";
})();
