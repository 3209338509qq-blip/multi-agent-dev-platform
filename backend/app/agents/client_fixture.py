"""Bind the unambiguous HTTP client in an initial, single-file pytest generation."""
import ast

_CLIENT_NAMES = {"c", "client", "api_client", "http_client", "test_client"}


def _parametrized(decorator, alias):
    """Custom decorators and indirect fixtures make the binding ambiguous."""
    if not isinstance(decorator, ast.Call) or not decorator.args or decorator.keywords:
        return False
    target = decorator.func
    if not (isinstance(target, ast.Attribute) and target.attr == "parametrize"
            and isinstance(target.value, ast.Attribute) and target.value.attr == "mark"
            and isinstance(target.value.value, ast.Name) and target.value.value.id == "pytest"):
        return False
    names = decorator.args[0]
    return (isinstance(names, ast.Constant) and isinstance(names.value, str)
            and alias not in {name.strip() for name in names.value.split(",")})


def bind_client(source: str) -> tuple[str, str] | None:
    """Only change the fixture's registration, never test code, arguments or assertions."""
    if len(source) > 60_000:
        return None
    try:
        module = ast.parse(source)
    except (ValueError, SyntaxError, RecursionError):
        return None

    functions = [item for item in module.body if isinstance(item, ast.FunctionDef)]
    tests = [f for f in functions if f.name.startswith("test_")]
    decorated = [f for f in functions if f not in tests and f.decorator_list]
    if not tests or len(decorated) != 1:
        return None
    fixture = decorated[0]
    if fixture.name not in _CLIENT_NAMES or len(fixture.decorator_list) != 1:
        return None
    # splitlines() also treats form feed inside a string as a newline, unlike the Python parser.
    if "\r" in source.replace("\r\n", ""):
        return None
    lines = source.split("\n")
    line = fixture.decorator_list[0].lineno - 1
    if lines[line].rstrip("\r") != "@pytest.fixture":
        return None

    block = fixture.body[-1]
    if not isinstance(block, ast.With) or len(block.items) != 1 or len(block.body) != 1:
        return None
    call, target = block.items[0].context_expr, block.items[0].optional_vars
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "TestClient"
            and isinstance(target, ast.Name) and target.id in _CLIENT_NAMES and target.id != fixture.name):
        return None
    alias = target.id
    statement = block.body[0]
    if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Yield)
            and isinstance(statement.value.value, ast.Name) and statement.value.value.id == alias):
        return None

    imports = set()
    for node in ast.walk(module):
        if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef)):
            return None
        if isinstance(node, ast.FunctionDef) and node is not fixture and (
                node not in functions or node.name in {alias, fixture.name, "pytest", "TestClient"}):
            return None
        if isinstance(node, ast.alias) and (node.name == "*" or (node.asname or node.name) in {alias, fixture.name}):
            return None
        if isinstance(node, ast.Name) and node.id in {fixture.name, "pytest_plugins"}:
            return None
        if isinstance(node, ast.arg) and node.arg == fixture.name:
            return None
        if isinstance(node, ast.Constant) and node.value == fixture.name:
            return None
    for node in module.body:
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            imports.update((getattr(node, "module", None), n.name) for n in node.names if not n.asname)
        elif node is not fixture and any(isinstance(n, ast.Name) and n.id in {alias, "pytest", "TestClient"}
                                         and isinstance(n.ctx, ast.Store) for n in ast.walk(node)):
            return None
    if (None, "pytest") not in imports or ("fastapi.testclient", "TestClient") not in imports:
        return None
    for test in tests:
        args = test.args
        if (not args.args or args.args[0].arg != alias or args.defaults or args.posonlyargs
                or any(not _parametrized(dec, alias) for dec in test.decorator_list)):
            return None

    lines[line] = lines[line].replace("@pytest.fixture", f'@pytest.fixture(name="{alias}")')
    return "\n".join(lines), f"已将测试客户端夹具 {fixture.name} 注册为用例使用的参数 {alias}。"
