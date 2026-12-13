(() => {
  const darkStyles = document.getElementById("dark-styles");
  const mediaByTheme = new Map([
    ["system", darkStyles.media],
    ["light", "not all"],
    ["dark", "all"],
  ]);
  const preferenceKey = "superradar-theme";
  let initialTheme = "system";

  try {
    const savedTheme = localStorage.getItem(preferenceKey);
    if (mediaByTheme.has(savedTheme)) initialTheme = savedTheme;
  } catch {
    // The device theme is still available when browser storage is blocked.
  }
  darkStyles.media = mediaByTheme.get(initialTheme);

  document.addEventListener("DOMContentLoaded", () => {
    const select = document.getElementById("theme-select");
    select.value = initialTheme;
    select.closest("label").hidden = false;
    select.addEventListener("change", () => {
      darkStyles.media = mediaByTheme.get(select.value);
      try {
        localStorage.setItem(preferenceKey, select.value);
      } catch {
        // The current page keeps the selected theme.
      }
    });
  });
})();
