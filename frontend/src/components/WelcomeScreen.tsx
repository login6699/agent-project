import { InputForm } from "./InputForm";
import type { UploadedDocument } from "@/lib/sessions";

interface WelcomeScreenProps {
  handleSubmit: (submittedInputValue: string, effort: string) => void;
  onCancel: () => void;
  isLoading: boolean;
  document: UploadedDocument | null;
  uploading: boolean;
  uploadError: string | null;
  onUpload: (file: File) => void;
  onRemoveDocument: () => void;
  initialQuestion?: string;
  initialEffort?: string;
}

export const WelcomeScreen: React.FC<WelcomeScreenProps> = ({
  handleSubmit,
  onCancel,
  isLoading,
  document,
  uploading,
  uploadError,
  onUpload,
  onRemoveDocument,
  initialQuestion,
  initialEffort,
}) => (
  <div className="h-full flex flex-col items-center justify-center text-center px-4 flex-1 w-full max-w-3xl mx-auto gap-4">
    <div>
      <h1 className="text-5xl md:text-6xl font-semibold text-neutral-100 mb-3">
        研究工作台
      </h1>
      <p className="text-xl md:text-2xl text-neutral-400">
        输入问题，开始一份有来源的研究
      </p>
    </div>
    <div className="w-full mt-4">
      <InputForm
        onSubmit={handleSubmit}
        isLoading={isLoading}
        onCancel={onCancel}
        hasHistory={false}
        document={document}
        uploading={uploading}
        uploadError={uploadError}
        onUpload={onUpload}
        onRemoveDocument={onRemoveDocument}
        initialQuestion={initialQuestion}
        initialEffort={initialEffort}
      />
    </div>
    <p className="text-xs text-neutral-500">
      Powered by DeepSeek, Tavily, and LangGraph.
    </p>
  </div>
);
