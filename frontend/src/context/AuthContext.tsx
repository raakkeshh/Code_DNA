import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import {
  apiClient,
  clearCsrfToken,
  setCsrfToken,
  setOnUnauthorizedCallback,
} from '../api/client';
import type { UserPublic } from '../types/api';

interface AuthContextValue {
  user: UserPublic | null;
  preferences: Record<string, unknown>;
  loadingAuth: boolean;
  sessionExpiredNotice: string | null;
  clearSessionNotice: () => void;
  login: (email: string, password: string) => Promise<void>;
  register: (name: string, email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshSession: () => Promise<void>;
  updateLocalUser: (user: UserPublic) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserPublic | null>(null);
  const [preferences, setPreferences] = useState<Record<string, unknown>>({});
  const [loadingAuth, setLoadingAuth] = useState(true);
  const [sessionExpiredNotice, setSessionExpiredNotice] = useState<string | null>(null);

  const refreshSession = useCallback(async () => {
    try {
      const res = await apiClient.getMe();
      setCsrfToken(res.csrf_token);
      setUser(res.user);
      setPreferences(res.preferences || {});
      setSessionExpiredNotice(null);
    } catch {
      clearCsrfToken();
      setUser(null);
      setPreferences({});
    } finally {
      setLoadingAuth(false);
    }
  }, []);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  useEffect(() => {
    setOnUnauthorizedCallback(() => {
      clearCsrfToken();
      setUser((prev) => {
        if (prev !== null) {
          setSessionExpiredNotice('Your session has expired. Please sign in again.');
        }
        return null;
      });
      setPreferences({});
    });
    return () => setOnUnauthorizedCallback(null);
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const res = await apiClient.login({ email, password });
    setCsrfToken(res.csrf_token);
    setUser(res.user);
    setPreferences(res.preferences || {});
    setSessionExpiredNotice(null);
  }, []);

  const register = useCallback(async (name: string, email: string, password: string) => {
    const res = await apiClient.register({ name, email, password });
    setCsrfToken(res.csrf_token);
    setUser(res.user);
    setPreferences(res.preferences || {});
    setSessionExpiredNotice(null);
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiClient.logout();
    } catch {
      // Clear local auth state even if network logout fails
    } finally {
      clearCsrfToken();
      setUser(null);
      setPreferences({});
      setSessionExpiredNotice(null);
    }
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        preferences,
        loadingAuth,
        sessionExpiredNotice,
        clearSessionNotice: () => setSessionExpiredNotice(null),
        login,
        register,
        logout,
        refreshSession,
        updateLocalUser: setUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
