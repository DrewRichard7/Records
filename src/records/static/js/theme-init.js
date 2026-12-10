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
  const supportedFabPositions = ["left", "center", "right"];
  const mode = readPreference("records-color-mode", "dark");
  const theme = readPreference("records-theme", "default");
  const fabPosition = readPreference("records-fab-position", "center");
  root.dataset.theme = supportedThemes.includes(theme) ? theme : "default";
  root.dataset.colorMode = mode === "light" ? "light" : "dark";
  root.dataset.fabPosition = supportedFabPositions.includes(fabPosition) ? fabPosition : "center";
})();
