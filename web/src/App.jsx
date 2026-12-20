import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import {
  AppBar,
  Button,
  BottomNavigation,
  BottomNavigationAction,
  Box,
  Chip,
  CssBaseline,
  Divider,
  Drawer,
  IconButton,
  List,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Menu,
  MenuItem,
  Stack,
  ThemeProvider,
  Toolbar,
  Tooltip,
  Typography,
  useMediaQuery,
  useTheme,
} from "@mui/material";
import AddToHomeScreenIcon from "@mui/icons-material/AddToHomeScreen";
import DashboardIcon from "@mui/icons-material/Dashboard";
import TimelineIcon from "@mui/icons-material/Timeline";
import StorageIcon from "@mui/icons-material/Storage";
import ChecklistIcon from "@mui/icons-material/Checklist";
import FactCheckIcon from "@mui/icons-material/FactCheck";
import SettingsIcon from "@mui/icons-material/Settings";
import AccountTreeIcon from "@mui/icons-material/AccountTree";
import MoreHorizIcon from "@mui/icons-material/MoreHoriz";
import WifiIcon from "@mui/icons-material/Wifi";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import MonitorHeartIcon from "@mui/icons-material/MonitorHeart";
import DarkModeIcon from "@mui/icons-material/DarkMode";
import LightModeIcon from "@mui/icons-material/LightMode";
import Overview from "./components/Overview.jsx";
const ActivityTimeline = lazy(() => import("./components/ActivityTimeline.jsx"));
const Sessions = lazy(() => import("./components/Sessions.jsx"));
const Todos = lazy(() => import("./components/Todos.jsx"));
const Usability = lazy(() => import("./components/Usability.jsx"));
const Settings = lazy(() => import("./components/Settings.jsx"));
const Lineage = lazy(() => import("./components/Lineage.jsx"));
const Network = lazy(() => import("./components/Network.jsx"));
const N8n = lazy(() => import("./components/N8n.jsx"));
const N8nEditor = lazy(() => import("./components/N8nEditor.jsx"));
const System = lazy(() => import("./components/System.jsx"));
const IncidentExplorer = lazy(() => import("./components/IncidentExplorer.jsx"));
import { makeTheme } from "./theme.js";
import { timeStr } from "./lib.js";
import { useLive } from "./useLive.js";

const VIEWS = [
  { id: "overview", label: "Overview", icon: <DashboardIcon /> },
  { id: "network", label: "Network", icon: <WifiIcon /> },
  { id: "system", label: "System", icon: <MonitorHeartIcon /> },
  { id: "evidence", label: "Incident Evidence", icon: <AccountTreeIcon /> },
  { id: "n8n", label: "n8n", icon: <AccountTreeIcon /> },
  { id: "n8n-editor", label: "n8n Editor", icon: <OpenInNewIcon /> },
  { id: "activity", label: "Activity", icon: <TimelineIcon /> },
  { id: "sessions", label: "Sessions", icon: <StorageIcon /> },
  { id: "lineage", label: "Lineage", icon: <AccountTreeIcon /> },
  { id: "todos", label: "Todos", icon: <ChecklistIcon /> },
  { id: "usability", label: "Usability", icon: <FactCheckIcon /> },
  { id: "settings", label: "Settings", icon: <SettingsIcon /> },
];

const MOBILE_PRIMARY = ["overview", "activity", "sessions", "lineage"];

const viewFromHash = () => {
  const raw = String(window.location.hash || "").replace(/^#/, "");
  const id = raw.split(/[^A-Za-z0-9_-]/)[0];
  return VIEWS.some((v) => v.id === id) ? id : "overview";
};

function Shell({ mode, onToggleMode, canInstall, onInstall }) {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down("md"));
  const [view, setView] = useState(viewFromHash);
  const [moreEl, setMoreEl] = useState(null);
  const live = useLive();
  const current = VIEWS.find((v) => v.id === view) || VIEWS[0];

  useEffect(() => {
    const onHash = () => setView(viewFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    document.title = `opencode observability · ${current.label}`;
    window.scrollTo({ top: 0, behavior: "auto" });
  }, [view, current.label]);

  const selectView = (id) => {
    if (id === view) return;
    if (window.location.hash === `#${id}`) setView(id);
    else window.location.hash = id;
  };

  return (
    <Box sx={{ display: "flex", minHeight: "100vh", bgcolor: "background.default" }}>
      <Box
        component="a"
        href="#main"
        sx={{
          position: "fixed",
          left: -9999,
          top: 8,
          zIndex: 2000,
          px: 2,
          py: 1,
          minHeight: 44,
          display: "inline-flex",
          alignItems: "center",
          borderRadius: 1,
          bgcolor: "#1a7f37",
          color: "#fff",
          fontWeight: 700,
          "&:focus": { left: 8 },
        }}
      >
        Skip to main content
      </Box>
      <AppBar position="fixed" color="inherit" sx={{ zIndex: theme.zIndex.drawer + 1, bgcolor: "background.paper" }}>
        <Toolbar sx={{ gap: 1, minHeight: { xs: 56, md: 64 } }}>
          <Box
            sx={{
              width: 30,
              height: 30,
              borderRadius: 1.5,
              bgcolor: "primary.main",
              display: "grid",
              placeItems: "center",
              flexShrink: 0,
            }}
          >
            <TimelineIcon sx={{ fontSize: 19, color: "#0d1117" }} />
          </Box>
          <Typography component="div" variant="h6" sx={{ letterSpacing: "-.02em", fontSize: { xs: "0.95rem", sm: "1.1rem" }, display: "block" }}>
            observability
          </Typography>
          <Chip
            size="small"
            color={live.connected ? "success" : live.polling ? "warning" : "default"}
            label={live.connected ? "live" : live.polling ? "polling" : "offline"}
            variant={live.connected || live.polling ? "filled" : "outlined"}
          />
          {live.shed && <Chip size="small" color="warning" label="paused" />}
          <Box sx={{ flexGrow: 1 }} />
          <Typography variant="caption" color="text.secondary" sx={{ display: { xs: "none", sm: "block" } }}>
            {live.last ? `updated ${timeStr(live.last)}` : "waiting for stream"}
          </Typography>
          {canInstall && (
            <>
              <Button
                size="small"
                variant="outlined"
                startIcon={<AddToHomeScreenIcon />}
                onClick={onInstall}
                sx={{ display: { xs: "none", sm: "inline-flex" } }}
              >
                Install
              </Button>
              <Tooltip title="Install app">
                <IconButton aria-label="Install app" onClick={onInstall} sx={{ display: { xs: "inline-flex", sm: "none" } }}>
                  <AddToHomeScreenIcon />
                </IconButton>
              </Tooltip>
            </>
          )}
          <Tooltip title={mode === "dark" ? "Switch to light theme" : "Switch to dark theme"}>
            <IconButton aria-label="Toggle light or dark theme" onClick={onToggleMode}>
              {mode === "dark" ? <LightModeIcon /> : <DarkModeIcon />}
            </IconButton>
          </Tooltip>
        </Toolbar>
      </AppBar>

      <Drawer
        variant="permanent"
        sx={{
          display: { xs: "none", md: "block" },
          width: 236,
          flexShrink: 0,
          "& .MuiDrawer-paper": {
            width: 236,
            boxSizing: "border-box",
            top: 64,
            height: "calc(100% - 64px)",
            bgcolor: "background.default",
            borderRight: "1px solid",
            borderColor: "divider",
          },
        }}
      >
        <Box sx={{ p: 1.5 }}>
          <List aria-label="Views" sx={{ pt: 0 }}>
            {VIEWS.map((v) => (
              <ListItemButton
                key={v.id}
                selected={view === v.id}
                aria-current={view === v.id ? "page" : undefined}
                onClick={() => selectView(v.id)}
                sx={{ borderRadius: 2, mb: 0.5, minHeight: 44 }}
              >
                <ListItemIcon sx={{ minWidth: 38, color: view === v.id ? "primary.main" : "text.secondary" }}>
                  {v.icon}
                </ListItemIcon>
                <ListItemText primary={v.label} slotProps={{ primary: { sx: { fontWeight: view === v.id ? 700 : 500 } } }} />
              </ListItemButton>
            ))}
          </List>
          <Divider sx={{ my: 1.5 }} />
          <Button component="a" href="/" size="small" sx={{ mb: 1 }}>
            Classic view
          </Button>
          <Typography variant="caption" color="text.secondary" component="div">
            Local read-only · /api/stream
          </Typography>
          <Typography variant="caption" color="text.secondary" component="div">
            {live.last ? `updated ${timeStr(live.last)}` : "waiting"}
          </Typography>
        </Box>
      </Drawer>

      <Box component="main" id="main" tabIndex={-1} sx={{ flexGrow: 1, minWidth: 0, pt: { xs: "56px", md: "64px" }, pb: { xs: "80px", md: 0 }, outline: "none" }}>
        <Box sx={{ maxWidth: 1500, mx: "auto", p: { xs: 2, md: 3 } }}>
          <Suspense fallback={
            <Box role="status" aria-live="polite" sx={{ position: "fixed", top: 72, left: "50%", transform: "translateX(-50%)", zIndex: 2, px: 1.5, py: 0.75, borderRadius: 1, bgcolor: "background.paper", border: "1px solid", borderColor: "divider" }}>
              <Typography variant="caption">Loading view…</Typography>
            </Box>
          }>
            {view === "overview" && (
              <Overview
                cost={live.cost}
                onNavigate={selectView}
                lineageRev={live.lineageRev}
              />
            )}
            {view === "activity" && <ActivityTimeline activity={live.activity} shed={live.shed} />}
            {view === "network" && <Network />}
            {view === "system" && <System />}
            {view === "evidence" && <IncidentExplorer />}
            {view === "n8n" && <N8n />}
            {view === "n8n-editor" && <N8nEditor />}
            {view === "sessions" && <Sessions isMobile={isMobile} />}
            {view === "lineage" && <Lineage lineageRev={live.lineageRev} />}
            {view === "todos" && <Todos todos={live.todos} />}
            {view === "usability" && <Usability />}
            {view === "settings" && <Settings />}
          </Suspense>
        </Box>
      </Box>

      <BottomNavigation
        showLabels
        value={MOBILE_PRIMARY.includes(view) ? view : "more"}
        onChange={(e, v) => { if (v && v !== "more") selectView(v); }}
        sx={{
          display: { xs: "flex", md: "none" },
          position: "fixed",
          bottom: 0,
          left: 0,
          right: 0,
          zIndex: theme.zIndex.appBar,
          bgcolor: "background.paper",
        }}
      >
        {VIEWS.filter((v) => MOBILE_PRIMARY.includes(v.id)).map((v) => (
          <BottomNavigationAction key={v.id} value={v.id} label={v.label} icon={v.icon}
            aria-current={view === v.id ? "page" : undefined}
            sx={{ minWidth: 0, "& .MuiBottomNavigationAction-label": { fontSize: 11 } }} />
        ))}
        <BottomNavigationAction value="more" label="More" icon={<MoreHorizIcon />}
          onClick={(e) => setMoreEl(e.currentTarget)}
          aria-haspopup="menu" aria-expanded={Boolean(moreEl)}
          sx={{ minWidth: 0, "& .MuiBottomNavigationAction-label": { fontSize: 11 } }} />
      </BottomNavigation>
      <Menu anchorEl={moreEl} open={Boolean(moreEl)} onClose={() => setMoreEl(null)}>
        {VIEWS.filter((v) => !MOBILE_PRIMARY.includes(v.id)).map((v) => (
          <MenuItem key={v.id} selected={view === v.id}
            onClick={() => { selectView(v.id); setMoreEl(null); }}>
            <ListItemIcon>{v.icon}</ListItemIcon>
            <ListItemText>{v.label}</ListItemText>
          </MenuItem>
        ))}
        <Divider />
        <MenuItem component="a" href="/" target="_blank" rel="noopener">
          <ListItemIcon><TimelineIcon /></ListItemIcon>
          <ListItemText>Classic view</ListItemText>
        </MenuItem>
      </Menu>
    </Box>
  );
}

export default function App() {
  const [mode, setMode] = useState(() => {
    try {
      const saved = localStorage.getItem("ocweb-theme");
      if (saved === "light" || saved === "dark") return saved;
      return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
    } catch {
      return "dark";
    }
  });
  const theme = useMemo(() => makeTheme(mode), [mode]);
  const [installEvent, setInstallEvent] = useState(null);

  useEffect(() => {
    const onPrompt = (e) => {
      e.preventDefault();
      setInstallEvent(e);
    };
    const onInstalled = () => setInstallEvent(null);
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);

  const install = async () => {
    if (!installEvent) return;
    try {
      installEvent.prompt();
      await installEvent.userChoice;
    } catch {
      /* prompt unavailable */
    }
    setInstallEvent(null);
  };

  useEffect(() => {
    try {
      localStorage.setItem("ocweb-theme", mode);
    } catch {
      /* private mode */
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", mode === "dark" ? "#0d1117" : "#f6f8fa");
  }, [mode]);

  return (
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <Shell
        mode={mode}
        onToggleMode={() => setMode((m) => (m === "dark" ? "light" : "dark"))}
        canInstall={Boolean(installEvent)}
        onInstall={install}
      />
    </ThemeProvider>
  );
}
