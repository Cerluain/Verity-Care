// Tailwind v3 config for the prebuilt CSS at static/tailwind.css.
// Mirrors the inline config from static/theme.js so the built stylesheet matches
// what the CDN JIT used to generate at runtime. Rebuild with:
//   npm --prefix apps/dashboard run build:css
// (see scripts/build-css.sh). The resulting static/tailwind.css is committed.
const navy = {
  50: '#F1F4F9', 100: '#E1E8F2', 200: '#C3D1E4', 300: '#97AECB', 400: '#5F7FA6',
  500: '#34557F', 600: '#0B2545', 700: '#081C36', 800: '#061529', 900: '#040E1C', 950: '#020812',
};

module.exports = {
  content: ['./*.html', './static/**/*.js'],
  theme: {
    borderRadius: {
      none: '0', sm: '2px', DEFAULT: '4px', md: '4px', lg: '4px', xl: '4px',
      '2xl': '4px', '3xl': '4px', full: '9999px',
    },
    boxShadow: {
      sm: 'none', DEFAULT: 'none', md: 'none', lg: 'none', inner: 'none', none: 'none',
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
