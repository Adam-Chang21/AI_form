class ParseError(Exception):
    """範本無法解析（例如掃描版 PDF、文字無法正確讀出、格式不支援）。訊息直接顯示給使用者。"""
