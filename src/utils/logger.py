import logging
import os
from datetime import datetime

def setup_logger(module_name):
    \"\"\"结构化日志记录：按级别和模块过滤\"\"\"
    log_dir = "G:\\qlong-xzh\\logs"
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)
        
    logger = logging.getLogger(module_name)
    logger.setLevel(logging.DEBUG)
    
    # 格式化：时间 | 级别 | 模块 | 内容
    formatter = logging.Formatter('%(asctime)s | %(levelname)s | %(name)s | %(message)s')
    
    # 文件处理器
    file_handler = logging.FileHandler(os.path.join(log_dir, "system.log"), encoding='utf-8')
    file_handler.setFormatter(formatter)
    
    logger.addHandler(file_handler)
    return logger
