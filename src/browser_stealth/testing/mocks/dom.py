"""Легковесное DOM-дерево и парсер HTML для мокирования браузерных страниц."""

import re
from html.parser import HTMLParser


class DOMNode:
    """Узел легковесного DOM-дерева."""

    def __init__(
        self,
        tag: str,
        attrs: dict[str, str],
        parent: "DOMNode | None" = None,
    ) -> None:
        """Инициализирует узел DOM.

        Args:
            tag: Название тега.
            attrs: Словарь HTML-атрибутов.
            parent: Родительский узел или None для корня.
        """
        self.tag: str = tag.lower()
        self.attrs: dict[str, str] = attrs
        self.children: list[DOMNode] = []
        self.parent: DOMNode | None = parent
        self._direct_text: list[str] = []

    @property
    def text(self) -> str:
        """Возвращает весь видимый текстовый контент узла и его потомков.

        Returns:
            Строка с объединенным текстовым контентом.
        """
        collected: list[str] = []

        def _walk(node: DOMNode) -> None:
            for chunk in node._direct_text:
                cleaned = chunk.strip()
                if cleaned:
                    collected.append(cleaned)
            for child in node.children:
                _walk(child)

        _walk(self)
        return " ".join(collected)

    def select(self, selector: str) -> "DOMNode | None":
        """Находит первый узел, соответствующий CSS селектору.

        Args:
            selector: CSS селектор.

        Returns:
            Найденный узел DOMNode или None.
        """
        results = self.select_all(selector)
        return results[0] if results else None

    def select_all(self, selector: str) -> list["DOMNode"]:
        """Находит все узлы, соответствующие CSS селектору.

        Поддерживает дочерний комбинатор ``>``, descendant-комбинатор (пробел),
        compound-селекторы вида ``a.buy-btn[data-id="101"]``, ``#id``, классы и
        атрибуты.

        Args:
            selector: CSS селектор.

        Returns:
            Список найденных узлов DOMNode в порядке документа.
        """
        stages = _parse_css_selector(selector)
        if not stages:
            return []
        candidates = [
            node for node in self._collect_descendants() if _matches_compound(node, stages[0][1])
        ]
        for combinator, compound in stages[1:]:
            next_candidates: list[DOMNode] = []
            for candidate in candidates:
                pool = (
                    candidate.children
                    if combinator == "child"
                    else candidate._collect_descendants()
                )
                for node in pool:
                    if node not in next_candidates and _matches_compound(node, compound):
                        next_candidates.append(node)
            candidates = next_candidates
            if not candidates:
                break
        return candidates

    def _collect_descendants(self) -> list["DOMNode"]:
        """Рекурсивно собирает всех потомков узла."""
        descendants: list[DOMNode] = []

        def _walk(node: DOMNode) -> None:
            for child in node.children:
                descendants.append(child)
                _walk(child)

        _walk(self)
        return descendants


def _tokenize_css_selector(selector: str) -> list[str]:
    """Разбивает селектор на compound-часть и комбинаторы ``>``."""
    tokens: list[str] = []
    buf: list[str] = []
    bracket_depth = 0
    quote: str | None = None
    for ch in selector.strip():
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch == "[":
            bracket_depth += 1
            buf.append(ch)
            continue
        if ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            buf.append(ch)
            continue
        if bracket_depth == 0 and ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
            continue
        if bracket_depth == 0 and ch == ">":
            if buf:
                tokens.append("".join(buf))
                buf = []
            tokens.append(">")
            continue
        buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def _parse_css_selector(selector: str) -> list[tuple[str, str]]:
    """Строит последовательность ``(комбинатор, compound)`` для селектора."""
    tokens = _tokenize_css_selector(selector)
    stages: list[tuple[str, str]] = []
    pending: str = "desc"
    for token in tokens:
        if token == ">":
            pending = "child"
            continue
        combinator = "" if not stages else pending
        stages.append((combinator, token))
        pending = "desc"
    return stages


_COMPOUND_TOKEN_RE = re.compile(
    r"(?P<tag>[a-zA-Z][a-zA-Z0-9_-]*|\*)|(?P<id>#[a-zA-Z0-9_-]+)|"
    r"(?P<cls>\.[a-zA-Z0-9_-]+)|(?P<attr>\[[^\]]+\])"
)
_ATTR_SELECTOR_RE = re.compile(
    r"^\[\s*([a-zA-Z0-9_:-]+)\s*(?:(\^=|\$=|\*=|~=|==|=)\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\]]*?)))?\s*\]$"
)


def _matches_attr(node: DOMNode, token: str) -> bool:
    """Проверяет соответствие атрибутного селектора ``[attr...]``."""
    match = _ATTR_SELECTOR_RE.match(token)
    if not match:
        return False
    attr_name, operator, quoted_double, quoted_single, raw_value = match.groups()
    if attr_name not in node.attrs:
        return False
    if operator is None:
        return True
    expected = quoted_double if quoted_double is not None else quoted_single
    if expected is None:
        expected = (raw_value or "").strip()
    actual = node.attrs.get(attr_name, "")
    if operator in ("=", "=="):
        return actual == expected
    if operator == "*=":
        return expected in actual
    if operator == "^=":
        return actual.startswith(expected)
    if operator == "$=":
        return actual.endswith(expected)
    if operator == "~=":
        return expected in actual.split()
    return False


def _matches_compound(node: DOMNode, compound: str) -> bool:
    """Проверяет compound-селектор (тег, id, классы, атрибуты в любом сочетании)."""
    if not compound:
        return False
    pos = 0
    matched_any = False
    while pos < len(compound):
        match = _COMPOUND_TOKEN_RE.match(compound, pos)
        if match is None or match.end() == pos:
            return False
        token = match.group(0)
        if match.group("tag") is not None:
            if token != "*" and node.tag != token.lower():
                return False
        elif match.group("id") is not None:
            if node.attrs.get("id") != token[1:]:
                return False
        elif match.group("cls") is not None:
            if token[1:] not in node.attrs.get("class", "").split():
                return False
        elif match.group("attr") is not None and not _matches_attr(node, token):
            return False
        matched_any = True
        pos = match.end()
    return matched_any


def _matches_simple_selector(node: DOMNode, selector: str) -> bool:
    """Проверяет совпадение простого/compound-селектора с узлом."""
    return _matches_compound(node, selector)


def _matches_compound_selector(node: DOMNode, selector: str, root_scope: DOMNode) -> bool:
    """Проверяет соответствие узла составному селектору (включая предков)."""
    stages = _parse_css_selector(selector)
    if not stages:
        return False
    if not _matches_compound(node, stages[-1][1]):
        return False
    if len(stages) == 1:
        return True
    curr = node.parent
    idx = len(stages) - 2
    while curr is not None and curr is not root_scope.parent and idx >= 0:
        combinator = stages[idx + 1][0]
        if _matches_compound(curr, stages[idx][1]):
            idx -= 1
            continue
        if combinator == "child":
            return False
        curr = curr.parent
    return idx < 0


def _parse_inline_style(node: DOMNode) -> dict[str, str]:
    """Разбирает инлайновый ``style`` узла в словарь свойство → значение."""
    raw = node.attrs.get("style")
    if not raw:
        return {}
    result: dict[str, str] = {}
    for declaration in raw.split(";"):
        if ":" not in declaration:
            continue
        key, value = declaration.split(":", 1)
        result[key.strip().lower()] = value.strip().lower()
    return result


def is_node_visible(node: DOMNode) -> bool:
    """Проверяет базовую видимость узла с учётом attrs/style и предков.

    Учитывает ``hidden``, ``aria-hidden="true"``, ``type="hidden"`` и
    инлайновые ``display:none`` / ``visibility:hidden`` / ``opacity:0``.

    Args:
        node: Проверяемый узел.

    Returns:
        ``True``, если узел и его предки не скрыты явными атрибутами/стилями.
    """
    current: DOMNode | None = node
    while current is not None:
        if "hidden" in current.attrs:
            return False
        if current.attrs.get("aria-hidden", "").strip().lower() == "true":
            return False
        if current.tag == "input" and current.attrs.get("type", "").strip().lower() == "hidden":
            return False
        style = _parse_inline_style(current)
        display = style.get("display", "").replace(" ", "")
        if display == "none":
            return False
        visibility = style.get("visibility", "").replace(" ", "")
        if visibility in ("hidden", "collapse"):
            return False
        opacity = style.get("opacity")
        if opacity is not None:
            try:
                if float(opacity) <= 0.0:
                    return False
            except ValueError:
                pass
        current = current.parent
    return True


class _TreeBuilder(HTMLParser):
    """Парсер HTML для построения дерева DOMNode."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: DOMNode = DOMNode(tag="html_root", attrs={})
        self._stack: list[DOMNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Обрабатывает открывающий HTML тег и создает узел в DOM.

        Args:
            tag: Имя тега.
            attrs: Список пар атрибутов (имя, значение).
        """
        attr_dict = {k: v or "" for k, v in attrs}
        parent = self._stack[-1]
        node = DOMNode(tag=tag, attrs=attr_dict, parent=parent)
        parent.children.append(node)
        # Самозакрывающиеся теги не добавляем в стек
        void_tags = {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
        if tag.lower() not in void_tags:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        """Обрабатывает закрывающий HTML тег, схлопывая стек.

        Args:
            tag: Имя закрываемого тега.
        """
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag.lower():
                self._stack = self._stack[:i]
                break

    def handle_data(self, data: str) -> None:
        """Обрабатывает текстовые фрагменты внутри текущего узла.

        Args:
            data: Текстовые данные.
        """
        if self._stack:
            self._stack[-1]._direct_text.append(data)


def parse_html_dom(html_content: str) -> DOMNode:
    """Парсит HTML-строку и возвращает корневой узел DOM.

    Args:
        html_content: Сырая строка HTML.

    Returns:
        Корневой узел DOMNode.
    """
    builder = _TreeBuilder()
    builder.feed(html_content)
    return builder.root
