import React from 'react';

interface ErrorBoundaryState {
  hasError: boolean;
  errorMessage: string;
}

export class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, errorMessage: '' };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      errorMessage: error?.message || 'An unexpected rendering error occurred.',
    };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="m-6 rounded-md border border-[#E6C5C5] bg-[#FBF0F0] p-5 text-sm text-danger space-y-3">
          <div className="font-semibold">Workspace View Error</div>
          <p className="font-mono text-xs text-ink">{this.state.errorMessage}</p>
          <button
            type="button"
            onClick={() => this.setState({ hasError: false, errorMessage: '' })}
            className="rounded border border-danger bg-white px-3 py-1.5 text-xs font-medium text-danger hover:bg-canvas"
          >
            Reset View
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
