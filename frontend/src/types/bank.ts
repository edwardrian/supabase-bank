export type MessageStatus =
  | "pending"
  | "refining"
  | "searching"
  | "scraping"
  | "analyzing"
  | "evaluating"
  | "completed"
  | "failed";

export interface Conversation {
  id: string;
  user_id: string;
  title: string;
  summary: string;
  created_at: string;
  updated_at: string;
}

export interface RefinedQuery {
  refined_query: string;
  extraction_instructions: string;
  country?: string;
  product_type?: string;
  conversation_title?: string;
}

export interface BankOption {
  bank_name: string;
  product_name: string;
  interest_rate: string;
  term?: string;
  amount?: string;
  term_and_amount?: string;
  key_requirements: string;
  source_url: string;
  source_page?: number;
  tariff_month?: string;
  tariff_reference_id?: string;
}

export interface BankComparisonData {
  summary_answer?: string;
  options?: BankOption[];
  recommendations?: string[];
}

export interface EvaluationFeedback {
  passed: boolean;
  score: number;
  feedback: string;
  missing_aspects?: string[];
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  user_id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  status_detail: string | null;
  refined_query: RefinedQuery | null;
  extracted_data: BankComparisonData | null;
  evaluation_feedback: EvaluationFeedback | null;
  langsmith_run_id: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScrapedPage {
  id: string;
  message_id: string;
  user_id: string;
  url: string;
  bank_name: string | null;
  scrape_status: "success" | "failed" | "cached";
  error_message: string | null;
  scraped_at: string;
}

export interface MessageFeedback {
  id: string;
  message_id: string;
  user_id: string;
  score: -1 | 1;
  comment: string | null;
}
