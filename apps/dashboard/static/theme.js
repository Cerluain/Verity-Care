// Verity Care design system (Stitch "Verity Care" DESIGN.md) mapped onto Tailwind.
// Load synchronously right after the Tailwind CDN script:
//   <script src="https://cdn.tailwindcss.com"></script>
//   <script src="/static/theme.js"></script>
// It retunes the utilities the pages already use instead of rewriting every class:
// 4px corners everywhere, no shadows, hairline borders, warm off-white canvas,
// and every accent hue (teal, indigo, blue, sky) collapsed onto Ink Navy #0B2545.
// With the prebuilt tailwind.css in place, `tailwind` is no longer defined on the
// page (no runtime JIT). Skip the config shim in that case: the same values are
// already baked into static/tailwind.css by tailwind.config.js.
if (typeof tailwind === 'undefined') { /* no-op: using prebuilt tailwind.css */ } else
(function () {
  const navy = {
    50: '#F1F4F9', 100: '#E1E8F2', 200: '#C3D1E4', 300: '#97AECB', 400: '#5F7FA6',
    500: '#34557F', 600: '#0B2545', 700: '#081C36', 800: '#061529', 900: '#040E1C', 950: '#020812',
  };
  tailwind.config = {
    theme: {
      borderRadius: {
        none: '0', sm: '2px', DEFAULT: '4px', md: '4px', lg: '4px', xl: '4px',
        '2xl': '4px', '3xl': '4px', full: '9999px',
      },
      boxShadow: {
        sm: 'none', DEFAULT: 'none', md: 'none', lg: 'none', inner: 'none', none: 'none',
        // Micro-elevation, only for floating things (modals, popovers).
        xl: '0 1px 2px rgba(0,0,0,.04)', '2xl': '0 1px 2px rgba(0,0,0,.04)',
      },
      extend: {
        fontFamily: {
          sans: ['Inter', 'system-ui', '-apple-system', 'sans-serif'],
          display: ['"IBM Plex Sans"', 'Inter', 'system-ui', 'sans-serif'],
          mono: ['"JetBrains Mono"', 'ui-monospace', 'Menlo', 'monospace'],
        },
        colors: {
          navy,
          teal: navy, indigo: navy, blue: navy, sky: navy, cyan: navy, violet: navy,
          slate: { 50: '#FAFAF9', 200: '#E5E5E4', 300: '#D6D3D1' },
          green: { 600: '#16A34A' },
          red: { 600: '#DC2626' },
        },
      },
    },
  };
})();
