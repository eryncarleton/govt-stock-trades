from govt_stock_trades.tickers import Matcher, _share_class, _words, asset_name


def listing(symbol, name):
    return {"symbol": symbol, "name": name, "words": _words(name.split(" - ")[0]),
            "cls": _share_class(name.replace(" - ", " "))}


LISTINGS = [
    listing("LLY", "Eli Lilly and Company Common Stock"),
    listing("JKHY", "Jack Henry & Associates, Inc. - Common Stock"),
    listing("GOOGL", "Alphabet Inc. - Class A Common Stock"),
    listing("GOOG", "Alphabet Inc. - Class C Capital Stock"),
    listing("TJX", "TJX Companies, Inc. (The) Common Stock"),
    listing("NBIS", "Nebius Group N.V. - Class A Ordinary Shares"),
    listing("SQLV", "Royce Quant Small-Cap Value ETF"),
    listing("OBDC", "Blue Owl Capital Corporation Common Stock"),
    listing("OWL", "Blue Owl Capital Inc. Class A Common Stock"),
    listing("IGPT", "Invesco AI and Next Gen Software ETF"),
    listing("SPY", "SPDR S&P 500 ETF Trust"),
]
M = Matcher(LISTINGS)


def test_broker_style_names():
    assert M.match("LILLY ELI & CO") == "LLY"
    assert M.match("HENRY JACK & ASSOC INC") == "JKHY"
    assert M.match("TJX COS INC NEW") == "TJX"
    assert M.match("Nebius Group Inc.") == "NBIS"


def test_share_class_decides():
    assert M.match("ALPHABET INC CL A") == "GOOGL"
    assert M.match("Alphabet Inc") is None          # class not stated: ambiguous


def test_ambiguous_and_one_word_names_stay_blank():
    assert M.match("Quant") is None                 # a crypto token, not the Royce ETF
    assert M.match("Blue Owl Capital") is None      # OBDC or OWL?


def test_bare_and_leading_tickers():
    assert M.match("SPY") == "SPY"
    assert M.match("GAJPX") == "GAJPX"              # mutual fund symbol
    assert M.match("IGPT INVESCO AI AD NEXT GEN SFTWE ETF") == "IGPT"
    assert M.match("SPY Holdings Fund II, LLC") is None


def test_asset_name_strips_account_and_ticker():
    assert asset_name("Spouse's IRA #1: Apple Inc. (AAPL) RECEIVED OVER 30 DAYS AGO") == "Apple Inc"
