import { createContext, useContext, useState, type Dispatch, type PropsWithChildren, type SetStateAction } from "react";
import type { AnalysisResponse } from "./api";

type AnalysisResultContextValue = {
  analysisResponse: AnalysisResponse | null;
  setAnalysisResponse: Dispatch<SetStateAction<AnalysisResponse | null>>;
};

const AnalysisResultContext = createContext<AnalysisResultContextValue | null>(null);

export function AnalysisResultProvider({ children }: PropsWithChildren) {
  const [analysisResponse, setAnalysisResponse] = useState<AnalysisResponse | null>(null);

  return (
    <AnalysisResultContext.Provider value={{ analysisResponse, setAnalysisResponse }}>
      {children}
    </AnalysisResultContext.Provider>
  );
}

export function useAnalysisResult(): AnalysisResultContextValue {
  const context = useContext(AnalysisResultContext);
  if (!context) throw new Error("Analysis results must be used within AnalysisResultProvider.");
  return context;
}
