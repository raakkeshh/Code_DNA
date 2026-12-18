import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Layout } from './components/Layout';
import { LoadingState } from './components/StateViews';
import { AuthProvider, useAuth } from './context/AuthContext';
import { WorkspaceProvider } from './context/WorkspaceContext';
import { AIAssistantPage } from './pages/AIAssistantPage';
import { AuthPage } from './pages/AuthPage';
import { CodeExplorerPage } from './pages/CodeExplorerPage';
import { CodeQualityPage } from './pages/CodeQualityPage';
import { DependencyGraphPage } from './pages/DependencyGraphPage';
import { ImpactAnalysisPage } from './pages/ImpactAnalysisPage';
import { OverviewPage } from './pages/OverviewPage';
import { RepositoriesPage } from './pages/RepositoriesPage';
import { SettingsPage } from './pages/SettingsPage';

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loadingAuth } = useAuth();
  const location = useLocation();

  if (loadingAuth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas p-6">
        <div className="w-full max-w-sm">
          <LoadingState message="Verifying session..." />
        </div>
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" state={{ from: `${location.pathname}${location.search}` }} replace />;
  }

  return <>{children}</>;
}

function GuestOnly({ children }: { children: React.ReactNode }) {
  const { user, loadingAuth } = useAuth();
  if (loadingAuth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas p-6">
        <div className="w-full max-w-sm">
          <LoadingState message="Checking workspace session..." />
        </div>
      </div>
    );
  }
  if (user) {
    return <Navigate to="/" replace />;
  }
  return <>{children}</>;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route
        path="/login"
        element={
          <GuestOnly>
            <AuthPage initialMode="login" />
          </GuestOnly>
        }
      />
      <Route
        path="/signup"
        element={
          <GuestOnly>
            <AuthPage initialMode="signup" />
          </GuestOnly>
        }
      />
      <Route
        path="/*"
        element={
          <RequireAuth>
            <Layout>
              <Routes>
                <Route path="/" element={<OverviewPage />} />
                <Route path="/repositories" element={<RepositoriesPage />} />
                <Route path="/explorer" element={<CodeExplorerPage />} />
                <Route path="/graph" element={<DependencyGraphPage />} />
                <Route path="/impact" element={<ImpactAnalysisPage />} />
                <Route path="/quality" element={<CodeQualityPage />} />
                <Route path="/search" element={<Navigate to="/explorer" replace />} />
                <Route path="/assistant" element={<AIAssistantPage />} />
                <Route path="/settings" element={<SettingsPage />} />
              </Routes>
            </Layout>
          </RequireAuth>
        }
      />
    </Routes>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <AuthProvider>
          <WorkspaceProvider>
            <AppRoutes />
          </WorkspaceProvider>
        </AuthProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}
