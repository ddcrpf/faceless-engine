import { createTheme } from '@mui/material/styles'

export const theme = createTheme({
  palette: {
    mode: 'dark',
    primary: { main: '#e0b15a' },
    secondary: { main: '#8ec5a8' },
    background: { default: '#171513', paper: '#211e1a' },
    error: { main: '#e57c71' },
    warning: { main: '#e0b15a' },
    success: { main: '#8ec5a8' },
  },
  shape: { borderRadius: 10 },
  typography: {
    fontFamily: 'Archivo, Arial, sans-serif',
    h1: { fontFamily: 'Instrument Serif, Georgia, serif' },
    h2: { fontFamily: 'Instrument Serif, Georgia, serif' },
    h3: { fontFamily: 'Instrument Serif, Georgia, serif' },
  },
  components: {
    MuiButton: { defaultProps: { disableElevation: true } },
    MuiPaper: { styleOverrides: { root: { backgroundImage: 'none' } } },
  },
})
