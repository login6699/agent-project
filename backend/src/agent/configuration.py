import os
from pydantic import BaseModel, Field
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig


class Configuration(BaseModel):
    """Agent 的运行配置。"""

    query_generator_model: str = Field(
        default="deepseek-chat",
        metadata={
            "description": "Agent 用于生成查询的语言模型名称。"
        },
    )

    reflection_model: str = Field(
        default="deepseek-chat",
        metadata={
            "description": "Agent 用于反思的语言模型名称。"
        },
    )

    answer_model: str = Field(
        default="deepseek-chat",
        metadata={
            "description": "Agent 用于生成回答的语言模型名称。"
        },
    )

    number_of_initial_queries: int = Field(
        default=3,
        metadata={"description": "需要生成的初始搜索查询数量。"},
    )

    max_research_loops: int = Field(
        default=2,
        metadata={"description": "研究循环的最大次数。"},
    )

    @classmethod
    def from_runnable_config(
        cls, config: Optional[RunnableConfig] = None
    ) -> "Configuration":
        """Create a Configuration instance from a RunnableConfig."""
        configurable = (
            config["configurable"] if config and "configurable" in config else {}
        )

        # 从环境变量或运行配置中读取原始值
        raw_values: dict[str, Any] = {
            name: os.environ.get(name.upper(), configurable.get(name))
            for name in cls.model_fields.keys()
        }

        # 去掉值为 None 的项
        values = {k: v for k, v in raw_values.items() if v is not None}

        return cls(**values)
