from dataclasses import dataclass
from typing import List, Optional


@dataclass
class PageDocument:
    title: str
    url: str
    content: str
    category: str = "general"
    pages: Optional[List[str]] = None


@dataclass
class IndexedChunk:
    chunk_id: str
    page_title: str
    page_url: str
    category: str
    text: str
    page_number: int = 1
    section_path: str = ""
    contains_table: bool = False
    citation: str = ""
