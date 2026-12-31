import {
  createContext,
  useCallback,
  useContext,
  useState,
  type Dispatch,
  type PropsWithChildren,
  type SetStateAction,
} from "react";
import type { AnalysisResponse } from "./api";

type AnalysisResultContextValue = {
  original: string;
  requirements: string;
  project: import("./projectArchive").ProjectFile[];
  setProject: Dispatch<
    SetStateAction<import("./projectArchive").ProjectFile[]>
  >;
  remember: (result: AnalysisResponse, source: string, brief?: string) => void;
  analysisResponse: AnalysisResponse | null;
  setAnalysisResponse: Dispatch<SetStateAction<AnalysisResponse | null>>;
};

const AnalysisResultContext = createContext<AnalysisResultContextValue | null>(
  null,
);

export function AnalysisResultProvider({ children }: PropsWithChildren) {
  const [analysisResponse, setResponse] = useState<AnalysisResponse | null>(
    null,
  );

  const [requirements, setRequirements] = useState("");
  const [project, setProject] = useState<
    import("./projectArchive").ProjectFile[]
  >([]);
  const [original, setOriginal] = useState("");
  const setAnalysisResponse = useCallback<
    Dispatch<SetStateAction<AnalysisResponse | null>>
  >((value) => {
    setOriginal("");
    setRequirements("");
    setResponse(value);
  }, []);
  function remember(result: AnalysisResponse, source: string, brief = "") {
    setRequirements(brief);
    setResponse(result);
    setOriginal(source);
  }
  return (
    <AnalysisResultContext.Provider
      value={{
        requirements,
        project,
        setProject,
        analysisResponse,
        setAnalysisResponse,
        original,
        remember,
      }}
    >
      {children}
    </AnalysisResultContext.Provider>
  );
}

export function useAnalysisResult(): AnalysisResultContextValue {
  const context = useContext(AnalysisResultContext);
  if (!context)
    throw new Error(
      "Analysis results must be used within AnalysisResultProvider.",
    );
  return context;
}
