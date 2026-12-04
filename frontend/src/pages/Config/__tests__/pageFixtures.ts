import type { AppConfig } from '../../../api/types'

/** 桌面配置页 smoke 用的完整 AppConfig 骨架：字段齐全，值取安全默认。 */
export function makeAppConfig(): AppConfig {
  return {
    server: { host: '127.0.0.1', port: 8123 },
    browser: {
      headless: false,
      user_data_dir: 'browser-data',
      viewport_width: 1440,
      viewport_height: 900,
      user_agent: 'Mozilla/5.0',
    },
    antidetect: { qps: 1, min_delay_ms: 800, max_delay_ms: 1600, fail_pause_threshold: 3, fail_window_sec: 300 },
    waf: { enabled: true, login_check_interval_min: 30 },
    notifier: {
      default_channels: ['serverchan'],
      channels: {
        serverchan: true, pushplus: false, bark: false, telegram: false,
        wecom: false, dingtalk: false, webhook: false, ntfy: false,
      },
      quiet_hours: { enabled: false, start: '22:00', end: '08:00', critical_only: false, weekend_only: false },
      subscribed_events: [],
    },
    eval: {
      weights: { professional: 30, credit: 30, dispute: 20, price: 20 },
      thresholds: {
        on_sale_count: 10, post_count_30d: 5, top_category_ratio: 0.6,
        credit_score_min: 600, bad_review_max: 3, register_days_min: 180,
      },
      professional_keywords: ['验机', '原装'],
      pass_score: 60,
      auto_buy_score: 80,
      ai_auto_eval: true,
      ai_auto_deep_analyze: false,
      auto_collect_official: true,
      auto_collect_max_per_run: 20,
      auto_collect_dedup_window_minutes: 60,
      auto_collect_fail_pause_threshold: 3,
      ai_multi_run_suggestion: true,
      ai_suggestion_interval: 30,
    },
    search: { page_size: 20, sort_type: 'default', timeout: 15, regions: '', filter_tags: [], max_pages: 5 },
    price_strategy: {
      enabled_max: true, max_price: 800, enabled_min: true, min_price: 200,
      enabled_market_ratio: false, market_ratio: 0.8,
      enabled_top_n: false, top_n: 5,
    },
    batch_refresh: {
      enabled: false, interval_minutes: 60, batch_size: 20,
      max_items_per_run: 100, history_retention_days: 7,
    },
    buyer: {
      click_retry_times: 2, click_retry_interval: 500, confirm_button_timeout: 3,
      price_tolerance: 0.02, min_interval_between_orders: 5,
      takeover_timeout_min: 10, max_orders_per_day: 20,
    },
    account_rotator: { cooldown_sec: 300, fail_threshold: 3 },
    bargain_price: { percentile: 10 },
    task_scheduler: { default_interval_seconds: 300, auto_search_enabled: false, auto_search_concurrency: 2 },
    serverchan_send_key: '',
    pushplus_token: '',
    bark_server: '',
    bark_key: '',
    telegram_bot_token: '',
    telegram_chat_id: '',
    wecom_webhook: '',
    dingtalk_webhook: '',
    dingtalk_secret: '',
    webhook_url: '',
    ntfy_server: '',
    ntfy_topic: '',
    ntfy_token: '',
  }
}
