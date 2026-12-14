const glyphs = {
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M10 4v16M6 8h1m-1 4h1"/>',
  lanes: '<path d="M7 3 3 21M17 3l4 18M12 4v3m0 4v3m0 4v3"/>',
  fence:'<path d="M2 7h20v5H2zM6 12v7m12-7v7M5 19h2m10 0h2"/>',
  trees:'<path d="m9 3-6 9h3l-4 5h14l-4-5h3zm0 14v4m6-15 2-3 5 8h-2l3 5h-5m-1 3v2"/>',
  rotate:'<path d="M20 8a9 9 0 1 0 0 8m0-13v5h-5M2 12h20M12 3c-5 4-5 14 0 18 5-4 5-14 0-18Z"/>',
  map: '<path d="m3 5 6-2 6 3 6-2v15l-6 2-6-3-6 2zM9 3v15m6-12v15"/>',
  box: '<path d="m12 3 9 5v9l-9 5-9-5V8zM3 8l9 5 9-5m-9 5v9M7.5 5.5l9 5"/>',
  import: '<path d="M12 3v11m-5-5 5 5 5-5M4 15v5h16v-5"/>',
  route: '<circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="6" r="2.5"/><path d="M8 18h7a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h7"/>',
  area: '<path d="M6 4h4m4 0h4m2 2v4m0 4v4m-2 2h-4m-4 0H6m-2-2v-4m0-4V6"/><path d="M2 2h4v4H2zm16 0h4v4h-4zM2 18h4v4H2zm16 0h4v4h-4z" fill="currentColor" stroke="none"/>',
  mountain: '<path d="m2 19 8-14 5 8 2-4 5 10zM7 10l3 2 2-2"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  wand: '<path d="m4 20 11-11 3 3L7 23zM8 3v4m-2-2h4m8-4v4m-2-2h4m0 13v4m-2-2h4"/>',
  swap: '<path d="M7 20V4m-4 4 4-4 4 4m6-4v16m-4-4 4 4 4-4"/>',
  refresh: '<path d="M20 8a9 9 0 1 0 .3 7M20 3v5h-5"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  paths: '<path d="M5 20c0-6 8-4 8-10m-5 3c4 1 8 0 10-6M7 7l3-4 3 4m3 1 3-4 3 4"/>',
  settings: '<path d="M4 7h8m4 0h4m-16 10h3m4 0h9"/><circle cx="14" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  build: '<path d="m12 2 9 5-9 5-9-5zM3 12l9 5 9-5M3 17l9 5 9-5"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  enter: '<path d="M20 5v8H5m5-5-5 5 5 5"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  hand: '<path d="M7 13V7a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v6c0 4-2 7-6 7h-2c-2 0-3-1-5-3l-3-5c-.9-1.7 1-3 2.3-1.8L7 14"/>',
  pin: '<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 0 1 14 0z"/><circle cx="12" cy="10" r="2"/>',
  focus: '<path d="M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5"/><circle cx="12" cy="12" r="3"/>',
  plus: '<path d="M4 12h16M12 4v16"/>', minus: '<path d="M4 12h16"/>',
  cursor: '<path d="m5 3 14 9-7 1-3 7z"/>',
  database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v13c0 4 16 4 16 0V5M4 11c0 4 16 4 16 0"/>',
  folder: '<path d="M2 7V5a1 1 0 0 1 1-1h7l2 3h8a1 1 0 0 1 1 1v2M2 7v12h17l3-9H6l-2 7"/>',
  file: '<path d="M5 3h9l5 5v13H5zM14 3v6h5M8 14h8m-8 3h5"/>',
  download: '<path d="M12 3v11m-4-4 4 4 4-4M4 17v4h16v-4"/>'
};
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.classList.add('icon');
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  svg.innerHTML = glyphs[name] || '';
  return svg;
}
export function renderIcons(root = document) {
  for (const item of root.querySelectorAll('i[data-i]')) item.replaceWith(icon(item.dataset.i));
}
