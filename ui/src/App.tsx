import React from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider, CssBaseline } from '@mui/material';
import { AuthProvider, useAuth } from './context/AuthContext';
import { SessionProvider } from './context/SessionContext';
import { BrokerSessionOrchestratorProvider } from './context/BrokerSessionContext';
import { JobsProvider } from './context/JobsContext';
import Layout from './components/Layout';
import LoginPage from './pages/LoginPage';
import RegisterPage from './pages/RegisterPage';
import DashboardPage from './pages/DashboardPage';
import BrokerAccountsPage from './pages/BrokerAccountsPage';
import HoldingsPage from './pages/HoldingsPage';
import TradeHistoryPage from './pages/TradeHistoryPage';
import BuyEntriesPage from './pages/BuyEntriesPage';
import EntryStrategiesPage from './pages/EntryStrategiesPage';
import EntryCandidatesPage from './pages/EntryCandidatesPage';
import ExitCandidatesPage from './pages/ExitCandidatesPage';
import StrategyDetailPage from './pages/StrategyDetailPage';
// Legacy PlanPage removed from navigation; /plan redirects to Entry Strategies.
import GTTPage from './pages/GTTPage';
import JobsPage from './pages/JobsPage';
import AdminPage from './pages/AdminPage';
import { theme } from './theme';

function PrivateRoute({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();

  if (loading) {
    return null;
  }

  return user ? <>{children}</> : <Navigate to="/login" />;
}

function PublicRoute({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();

  if (loading) {
    return null;
  }

  return user ? <Navigate to="/dashboard" /> : <>{children}</>;
}

export default function App() {
  return (
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <BrowserRouter>
        <AuthProvider>
          <SessionProvider>
            <BrokerSessionOrchestratorProvider>
              <JobsProvider>
                <Routes>
                <Route
                  path="/login"
                  element={
                    <PublicRoute>
                      <LoginPage />
                    </PublicRoute>
                  }
                />
                <Route
                  path="/register"
                  element={
                    <PublicRoute>
                      <RegisterPage />
                    </PublicRoute>
                  }
                />
                <Route
                  path="/dashboard"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <DashboardPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/broker-connections"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <BrokerAccountsPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/sessions"
                  element={<Navigate to="/broker-connections" replace />}
                />
                <Route
                  path="/holdings"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <HoldingsPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/trade-history"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <TradeHistoryPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/entries"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <BuyEntriesPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/entry-strategies"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <EntryStrategiesPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/entry-candidates"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <EntryCandidatesPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/exit-candidates"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <ExitCandidatesPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/entry-strategies/:symbol"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <StrategyDetailPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route path="/plan" element={<Navigate to="/entry-strategies" replace />} />
                <Route
                  path="/gtt"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <GTTPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/jobs"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <JobsPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route
                  path="/admin"
                  element={
                    <PrivateRoute>
                      <Layout>
                        <AdminPage />
                      </Layout>
                    </PrivateRoute>
                  }
                />
                <Route path="/" element={<Navigate to="/dashboard" />} />
                </Routes>
              </JobsProvider>
            </BrokerSessionOrchestratorProvider>
          </SessionProvider>
        </AuthProvider>
      </BrowserRouter>
    </ThemeProvider>
  );
}
