/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        canvas: '#F7F5EF',
        surface: '#FFFFFF',
        subtle: '#EFECE3',
        border: '#E3DFD5',
        accent: '#B86A4B',
        'accent-hover': '#A1593C',
        ink: '#263C48',
        muted: '#5F717A',
        danger: '#A83832',
        warning: '#9F671B',
        success: '#2E6F52',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'sans-serif'],
        mono: ['JetBrains Mono', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
    },
  },
  plugins: [],
};
