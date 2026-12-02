const dark = location.hash === '#dark';
document.documentElement.dataset.tone = dark ? 'dark' : 'light';
const image = document.querySelector('img');
image.src = dark ? '/axis-mark-dark.png' : '/axis-mark-light.png';
const canvas = document.querySelector('canvas');
const ctx = canvas.getContext('2d');
function paint() {
  const w = innerWidth, h = innerHeight;
  canvas.width = Math.round(w * devicePixelRatio);
  canvas.height = Math.round(h * devicePixelRatio);
  ctx.scale(devicePixelRatio, devicePixelRatio);
  if (dark) {
    ctx.translate(w / 2, h * .48);
    ctx.rotate(-.28);
    for (let ring = 0; ring < 4; ring++) {
      const rx = w * (.32 + ring * .055), ry = h * (.18 + ring * .042);
      ctx.strokeStyle = 'rgba(231,184,103,.16)';
      ctx.beginPath();
      ctx.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = 'rgba(231,184,103,.52)';
      for (let i = 0; i < 23; i++) {
        const at = (i * 2.399963 + ring * 1.1) % (Math.PI * 2);
        const size = i % 7 === 0 ? 3 : 1.4;
        ctx.fillRect(Math.cos(at) * rx, Math.sin(at) * ry, size, size);
      }
    }
  } else {
    ctx.fillStyle = 'rgba(151,81,63,.16)';
    for (let y = 0; y < h; y += 8) {
      for (let x = 0; x < w; x += 8) {
        const wave = h * (.61 + .11 * Math.sin(x * .013) + .08 * Math.cos(x * .025));
        const distance = Math.min(1, Math.abs(x - w / 2) / (w * .33));
        const size = 2 * (1 - Math.abs(y - wave) / (h * .24)) * (1 + distance);
        if (size > 0) {
          ctx.beginPath();
          ctx.arc(x, y, size / 2, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
  }
}
paint();
addEventListener('resize', paint);
image.decode().catch(() => {}).then(() => requestAnimationFrame(() => requestAnimationFrame(() => {
  window.chrome?.webview?.postMessage('axis-splash-frame');
})));
