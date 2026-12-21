from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.test_emoji_turns import store  # noqa: F401
from tests.test_cluster_chat_stream import stream_environment  # noqa: F401
from api.routers.chat_sessions import HistorySearch, search_chat_history


@pytest.mark.asyncio
async def test_history_search(store):
    store.execute(text("INSERT INTO chat_sessions VALUES (43,2,NULL), (44,1,NULL)"))
    store.execute(text("""INSERT INTO chat_messages(session_id,user_id,role,content) VALUES
        (42,1,'user','A_5%!'), (42,1,'assistant','A_5%!'),
        (43,2,'user','A_5%!'), (44,2,'assistant','A_5%!'),
        (44,1,'user','aa55!'), (44,1,'system','A_5%!')"""))
    for query, expected in [('a_5%!', [42]), ('   ', []), ('missing', []), ('aa55', [44])]:
        assert await search_chat_history(HistorySearch(query=query), SimpleNamespace(id=1), store) == expected
