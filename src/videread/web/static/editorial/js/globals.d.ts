interface VidereadThemeApi {
  get(): string;
  set(theme: string): void;
}

interface VidereadSkinApi {
  get(): string;
  set(skin: string): void;
}

interface Window {
  videreadTheme?: VidereadThemeApi;
  videreadSkin?: VidereadSkinApi;
}
