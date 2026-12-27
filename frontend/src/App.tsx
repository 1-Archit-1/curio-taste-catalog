import { useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { apiClient } from "./api/client";
import { AuthProvider } from "./auth/AuthContext";
import { useAuth } from "./auth/useAuth";
import { Layout } from "./components/Layout";
import { CatalogsPage } from "./pages/CatalogsPage";
import { HowItWorksPage } from "./pages/HowItWorksPage";
import { LoginPage } from "./pages/LoginPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SourcesPage } from "./pages/SourcesPage";

function RequireAuth() {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="container">
        <p className="subtitle">Loading...</p>
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  return <Layout />;
}

/** New users (no TMDB key, no presets) land on How Curio works; everyone else on Catalogs. */
function HomeRedirect() {
  const [target, setTarget] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [settings, presets] = await Promise.all([
        apiClient.GET("/api/settings"),
        apiClient.GET("/api/presets"),
      ]);
      if (cancelled) return;
      const isNew =
        !settings.data?.keys.tmdb?.configured &&
        (presets.data?.presets.length ?? 0) === 0;
      setTarget(isNew ? "/how-it-works" : "/catalogs");
    })();
    return () => {
      cancelled = true;
    };
  }, []);
  return target ? <Navigate to={target} replace /> : null;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<RequireAuth />}>
        <Route index element={<HomeRedirect />} />
        <Route path="/how-it-works" element={<HowItWorksPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/catalogs" element={<CatalogsPage />} />
        <Route path="/sources" element={<SourcesPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export function App() {
  return (
    <BrowserRouter basename="/app">
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  );
}
