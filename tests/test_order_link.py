from mtg_collector.db.order_fields import order_link


def test_order_links_to_the_sellers_site():
    assert order_link("tcgplayer", "ABC-1") == "https://store.tcgplayer.com/myaccount/orderhistory?SearchString=ABC-1"
    assert order_link("cardkingdom", "162175023") == "https://www.cardkingdom.com/myaccount/invoice/162175023"
    assert order_link("other", "1") is None
    assert order_link("cardkingdom", None) is None
