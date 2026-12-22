import logging
from collections import Counter
from typing import Callable, Dict, List, Optional

from core.services.placement_guard import classify_broker_error


def _extract_broker_order_id(response) -> Optional[str]:
    """Best-effort extraction of a broker id without changing broker calls."""
    if response is None:
        return None
    if isinstance(response, dict):
        for key in ("order_id", "gtt_order_id", "id"):
            value = response.get(key)
            if value:
                return str(value)
        data = response.get("data")
        if isinstance(data, dict):
            for key in ("order_id", "gtt_order_id", "id"):
                value = data.get(key)
                if value:
                    return str(value)
    for attr in ("order_id", "gtt_order_id"):
        value = getattr(response, attr, None)
        if value:
            return str(value)
    return None


class GTTManager:
    def __init__(self, broker, cmp_manager, session):
        self.broker = broker
        self.cmp_manager = cmp_manager
        self.session = session

    def _parse_gtt(self, g: Dict) -> Dict:
        """Parses a GTT object to extract key details into a flat dictionary."""
        is_order_list = "orders" in g and isinstance(g["orders"], list)
        order_data = g["orders"][0] if is_order_list else g

        details = {
            "transaction_type": order_data.get("transaction_type"),
            "qty": order_data.get("quantity"),
            "price": order_data.get("price"),
            "symbol": order_data.get("tradingsymbol")
            or g.get("condition", {}).get("tradingsymbol"),
            "exchange": order_data.get("exchange")
            or g.get("condition", {}).get("exchange"),
            "id": g.get("id") or g.get("gtt_order_id") or order_data.get("id"),
            "status": g.get("status"),
            "created_at": g.get("created_at") or order_data.get("created_at"),
            "updated_at": g.get("updated_at") or order_data.get("updated_at"),
        }

        condition = g.get("condition") or {}
        trigger_values = g.get("trigger_values") or condition.get("trigger_values")
        trigger = None
        if isinstance(trigger_values, (list, tuple)):
            for value in trigger_values:
                try:
                    candidate = float(value)
                except (TypeError, ValueError):
                    continue
                if candidate > 0:
                    trigger = candidate
                    break

        # MARKET GTTs carry price=0. That is not a usable trigger; treating it
        # as one used to display 0 and suppress variance/buy-amount calculation.
        if trigger is None:
            try:
                price = float(order_data.get("price"))
            except (TypeError, ValueError):
                price = 0.0
            trigger = price if price > 0 else None

        details["trigger"] = trigger

        return details

    def _build_thesis_break_map(self) -> Dict[str, float]:
        """Build {symbol: thesis_break_price} from session entry levels."""
        tb_map: Dict[str, float] = {}
        try:
            levels = self.session.get_entry_levels()
            for entry in levels or []:
                sym = entry.get("symbol", "").upper()
                price = entry.get("thesis_break_price")
                if sym and price is not None:
                    tb_map[sym] = price
        except Exception as e:
            logging.warning(f"Failed to build thesis break map: {e}")
        return tb_map

    def place_orders(self, gtt_plan: List[Dict], dry_run: bool = False) -> List[Dict]:
        """
        Places GTT orders based on the generated plan.
        Skips symbols where thesis break has been triggered.
        """
        thesis_break_map = self._build_thesis_break_map()
        results = []
        for order in gtt_plan:
            if order.get("skip_reason"):
                results.append(
                    {**order, "status": "Skipped", "remarks": order["skip_reason"]}
                )
                continue

            symbol = order["symbol"]
            symbol_upper = symbol.replace("-BE", "").replace("#", "").upper()

            # Thesis break check
            tb_price = thesis_break_map.get(symbol_upper)
            ltp = order.get("ltp")
            if tb_price is not None and ltp and ltp <= tb_price:
                results.append(
                    {
                        **order,
                        "status": "Skipped",
                        "remarks": f"Thesis break at ₹{tb_price} — automated GTT blocked",
                    }
                )
                continue
            result = {
                "symbol": symbol,
                "price": order["price"],
                "trigger": order["trigger"],
                "status": "Success",
                "remarks": "",
            }

            if not dry_run:
                try:
                    broker_response = self.broker.place_gtt(
                        trigger_type=self.broker.GTT_TYPE_SINGLE,
                        tradingsymbol=symbol,
                        exchange=order["exchange"],
                        trigger_values=[order["trigger"]],
                        last_price=order["ltp"],
                        orders=[
                            {
                                "transaction_type": self.broker.TRANSACTION_TYPE_BUY,
                                "quantity": order["qty"],
                                "order_type": self.broker.ORDER_TYPE_LIMIT,
                                "product": self.broker.PRODUCT_CNC,
                                "price": order["price"],
                            }
                        ],
                    )
                    order_id = _extract_broker_order_id(broker_response)
                    if order_id:
                        result["order_id"] = order_id
                except Exception as e:
                    # A timeout/connection failure may mean the broker accepted
                    # the order. Report it as Uncertain and never auto-retry it.
                    result["status"] = classify_broker_error(e)
                    result["remarks"] = str(e)
                    logging.error(
                        "[ERROR] ❌ %s GTT result for %s: %s",
                        result["status"],
                        symbol,
                        e,
                    )

            result.setdefault("order_id", None)
            results.append(result)

        self.session.refresh_gtt_cache()
        return results

    # ──────────────── GTT Analysis ──────────────── #
    def analyze_gtt_buy_orders(self) -> List[Dict]:
        return self.analyze_gtt_orders(side="BUY")

    def _resolve_cmp(self, exchange: str, symbol: str, holdings_by_symbol: dict[str, dict]) -> float | None:
        """Resolve CMP using holding last_price first, then CMPManager.

        This matches the SELL protection/revision source (ExitRevisionService._resolve_cmp)
        so BUY and SELL orders show consistent CMP values.
        """
        symbol_clean = str(symbol or "").replace("-BE", "").strip().upper()
        holding = holdings_by_symbol.get(symbol_clean)
        if isinstance(holding, dict):
            last_price = holding.get("last_price")
            try:
                if last_price is not None and float(last_price) > 0:
                    return float(last_price)
            except (TypeError, ValueError):
                pass

        ltp = self.cmp_manager.get_cmp(exchange, symbol)
        if ltp is None:
            return None
        try:
            value = float(ltp)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def analyze_gtt_orders(self, side: str = "BUY") -> List[Dict]:
        try:
            requested_side = str(side or "BUY").strip().upper()
            if requested_side not in {"BUY", "SELL", "ALL"}:
                requested_side = "BUY"
            gtts = self.session.get_gtt_cache()
            logging.debug(f"=== GTT Cache: {len(gtts)} GTTs total ===")

            holdings_by_symbol: dict[str, dict] = {}
            try:
                for holding in (self.session.get_holdings() or []):
                    if not isinstance(holding, dict):
                        continue
                    sym = str(holding.get("tradingsymbol") or holding.get("symbol") or "").replace("-BE", "").strip().upper()
                    if sym:
                        holdings_by_symbol[sym] = holding
            except Exception as e:
                logging.debug(f"Could not load holdings for CMP resolution: {e}")

            orders = []

            for i, g in enumerate(gtts):
                details = self._parse_gtt(g)
                logging.debug(
                    f"GTT[{i}] parsed: status={details.get('status')}, type={details.get('transaction_type')}, symbol={details.get('symbol')}, exchange={details.get('exchange')}, trigger={details.get('trigger')}"
                )

                if details.get("status") != "active":
                    logging.debug(f"  -> Skipped: status is {details.get('status')}")
                    continue

                tx = str(details.get("transaction_type") or "").upper()
                if requested_side != "ALL" and tx != requested_side:
                    logging.debug(f"  -> Skipped: transaction_type={tx} (wanted {requested_side})")
                    continue

                symbol = details.get("symbol")
                exchange = details.get("exchange")
                trigger = details.get("trigger")

                if not symbol or not exchange or trigger is None:
                    logging.debug(
                        f"  -> Skipped: missing data - symbol={symbol}, exchange={exchange}, trigger={trigger}"
                    )
                    continue

                ltp = self._resolve_cmp(exchange, symbol, holdings_by_symbol)
                cmp_available = ltp is not None
                variance = None
                trigger_gap = None
                buy_amount = None
                estimated_proceeds = None
                qty = details.get("qty")
                if ltp is not None and trigger is not None and trigger > 0:
                    variance = round(((ltp - trigger) / trigger) * 100, 2)
                    trigger_gap = round(((ltp - trigger) / ltp) * 100, 2) if ltp > 0 else None
                    if qty:
                        if tx == "SELL":
                            estimated_proceeds = int(qty * (details.get("price") or trigger))
                        else:
                            # BUY regression guard: existing buy-amount semantics.
                            buy_amount = int(qty * ltp)

                orders.append(
                    {
                        "GTT ID": details.get("id"),
                        "Symbol": symbol,
                        "Exchange": exchange,
                        "Trigger Price": trigger,
                        "LTP": ltp,
                        "Variance (%)": variance,
                        "Trigger Gap (%)": trigger_gap,
                        "Qty": details.get("qty"),
                        "Buy Amount": buy_amount,
                        "Estimated Proceeds": estimated_proceeds,
                        "cmp_available": cmp_available,
                        # Additive fields used by the mobile cards; no extra broker calls.
                        "Side": tx or requested_side,
                        "Order Status": details.get("status") or "active",
                        "Order Price": details.get("price"),
                        "Broker": getattr(self.broker, "broker_name", "unknown"),
                        "Created At": details.get("created_at"),
                        "Updated At": details.get("updated_at"),
                    }
                )

            logging.debug(f"=== Returning {len(orders)} GTT orders after filtering ===")
            return sorted(orders, key=lambda x: x["Variance (%)"] or 0)

        except Exception as e:
            logging.error(f"Error computing GTT order analysis: {e}")
            return []

    def get_duplicate_gtt_symbols(self) -> List[str]:
        try:
            gtts = self.session.get_gtt_cache()

            active_buy_symbols = []
            for g in gtts:
                details = self._parse_gtt(g)
                if (
                    details.get("status") == "active"
                    and details.get("transaction_type")
                    == self.broker.TRANSACTION_TYPE_BUY
                    and details.get("symbol")
                ):
                    active_buy_symbols.append(details["symbol"])

            symbol_counts = Counter(active_buy_symbols)
            return [symbol for symbol, count in symbol_counts.items() if count > 1]

        except Exception as e:
            logging.error(f"Error computing duplicate GTT symbols: {e}")
            return []

    def get_total_buy_gtt_amount(self, threshold: Optional[float] = None) -> float:
        try:
            gtts = self.session.get_gtt_cache()
            total_amount = 0.0

            for g in gtts:
                details = self._parse_gtt(g)

                if details.get("status") != "active":
                    continue

                if (
                    details.get("transaction_type") != self.broker.TRANSACTION_TYPE_BUY
                    or not details.get("price")
                    or not details.get("qty")
                ):
                    continue

                if threshold is not None:
                    trigger = details.get("trigger")
                    symbol = details.get("symbol")
                    exchange = details.get("exchange")

                    if trigger is None or exchange is None or symbol is None:
                        continue

                    ltp = self.cmp_manager.get_cmp(exchange, symbol)

                    if ltp is None:
                        continue

                    variance = round(((ltp - trigger) / trigger) * 100, 2)
                    if variance > threshold:
                        continue

                total_amount += details["price"] * details["qty"]

            return round(total_amount, 2)

        except Exception as e:
            logging.error(f"Error computing total buy GTT amount: {e}")
            return 0.0

    # ──────────────── GTT Adjustment ──────────────── #
    def adjust_orders(
        self,
        orders: List[Dict],
        target_variance: float,
        adjust_fn: Callable[[float, float], tuple[float, float]],
    ) -> List[Dict]:
        modified = []
        failed = []
        for order in orders:
            variance = order.get("Variance (%)")
            ltp = order.get("LTP")

            if not order.get("cmp_available", ltp is not None):
                failed.append({
                    "Symbol": order["Symbol"],
                    "status": "failed",
                    "reason": "CMP not available"
                })
                continue

            if variance is not None and variance < target_variance:
                try:
                    new_trigger = round(ltp / (1 + target_variance / 100), 2)
                    new_price, new_trigger = adjust_fn(
                        order_price=new_trigger, ltp=ltp
                    )

                    self.broker.cancel_gtt(order["GTT ID"])
                    self.broker.place_gtt(
                        trigger_type=self.broker.GTT_TYPE_SINGLE,
                        tradingsymbol=order["Symbol"],
                        exchange=order["Exchange"],
                        trigger_values=[new_trigger],
                        last_price=ltp,
                        orders=[
                            {
                                "transaction_type": self.broker.TRANSACTION_TYPE_BUY,
                                "quantity": order["Qty"],
                                "order_type": self.broker.ORDER_TYPE_LIMIT,
                                "product": self.broker.PRODUCT_CNC,
                                "price": new_price,
                            }
                        ],
                    )
                    modified.append(
                        {
                            "Symbol": order["Symbol"],
                            "Trigger Price": new_trigger,
                            "LTP": ltp,
                            "Variance (%)": round(
                                ((ltp - new_trigger) / new_trigger) * 100, 2
                            ),
                        }
                    )

                except Exception as e:
                    logging.warning(f"Failed to modify GTT for {order['Symbol']}: {e}")
                    failed.append({
                        "Symbol": order["Symbol"],
                        "status": "failed",
                        "reason": str(e)
                    })
        self.session.refresh_gtt_cache()  # ✅ Refresh GTT cache after adjustment
        return modified + failed

    # ──────────────── GTT Deletion ──────────────── #
    def delete_orders_above_variance(
        self, orders: List[Dict], threshold: float
    ) -> List[Dict]:
        deleted = []
        failed = []
        for order in orders:
            variance = order.get("Variance (%)")
            if variance is None:
                failed.append({
                    "Symbol": order["Symbol"],
                    "status": "skipped",
                    "reason": "Variance not available (CMP missing)"
                })
                continue
            if variance > threshold:
                try:
                    self.broker.cancel_gtt(order["GTT ID"])
                    deleted.append({
                        "Symbol": order["Symbol"],
                        "status": "deleted"
                    })
                except Exception as e:
                    logging.warning(f"Failed to delete GTT for {order['Symbol']}: {e}")
                    failed.append({
                        "Symbol": order["Symbol"],
                        "status": "failed",
                        "reason": str(e)
                    })
        self.session.refresh_gtt_cache()  # ✅ Refresh GTT cache after deletion
        return deleted + failed

    def delete_gtts_for_symbols(self, symbols_to_delete: List[str]) -> List[str]:
        deleted_symbols = []
        try:
            gtts = self.session.get_gtt_cache()
            symbols_to_delete_set = set(symbols_to_delete)

            gtts_to_process = [
                g
                for g in gtts
                if self._parse_gtt(g).get("symbol") in symbols_to_delete_set
            ]

            for g in gtts_to_process:
                details = self._parse_gtt(g)
                symbol = details.get("symbol")
                status = details.get("status")
                gtt_id = details.get("id")

                if status == "active":
                    try:
                        self.broker.cancel_gtt(gtt_id)
                        deleted_symbols.append(symbol)
                        logging.debug(
                            f"✅ Deleted existing GTT for {symbol} (ID: {gtt_id})"
                        )
                    except Exception as e:
                        logging.warning(
                            f"Failed to delete GTT for {symbol} (ID: {gtt_id}): {e}"
                        )

            if deleted_symbols:
                self.session.refresh_gtt_cache()

        except Exception as e:
            logging.error(f"Error deleting GTTs for symbols: {e}")
        return list(set(deleted_symbols))

    def delete_gtts_by_ids(self, gtt_ids: List[str]) -> List[str]:
        deleted_ids = []
        try:
            gtts = self.session.get_gtt_cache()
            logging.debug(
                f"delete_gtts_by_ids: received ids={gtt_ids}, cache has {len(gtts)} GTTs"
            )
            ids_to_delete_set = set(str(gid) for gid in gtt_ids if gid)

            # Also build a symbol-to-GTT mapping for fallback
            symbol_to_gtt = {}
            for g in gtts:
                try:
                    details = self._parse_gtt(g)
                    symbol = details.get("symbol")
                    if symbol and details.get("status") == "active":
                        if symbol not in symbol_to_gtt:
                            symbol_to_gtt[symbol] = []
                        symbol_to_gtt[symbol].append(g)
                except Exception as e:
                    logging.warning(f"Error parsing GTT: {e}, g={g}")
                    continue

            # First try to match by ID
            gtts_to_process = []
            for g in gtts:
                try:
                    details = self._parse_gtt(g)
                    gtt_id_str = str(details.get("id") or "")
                    if gtt_id_str in ids_to_delete_set:
                        gtts_to_process.append(g)
                except Exception as e:
                    logging.warning(f"Error parsing GTT for ID match: {e}")
                    continue

            logging.debug(
                f"delete_gtts_by_ids: matched {len(gtts_to_process)} GTTs by ID"
            )

            # If no matches by ID, try matching by symbol
            if not gtts_to_process:
                for gid in gtt_ids:
                    if gid in symbol_to_gtt:
                        gtts_to_process.extend(symbol_to_gtt[gid])
                logging.debug(
                    f"delete_gtts_by_ids: matched {len(gtts_to_process)} GTTs by symbol"
                )

            for g in gtts_to_process:
                details = self._parse_gtt(g)
                gtt_id = details.get("id")
                status = details.get("status")

                if status == "active":
                    try:
                        self.broker.cancel_gtt(gtt_id)
                        deleted_ids.append(gtt_id)
                        logging.debug(f"✅ Deleted GTT ID: {gtt_id}")
                    except Exception as e:
                        logging.warning(f"Failed to delete GTT ID {gtt_id}: {e}")

            if deleted_ids:
                self.session.refresh_gtt_cache()

        except Exception as e:
            logging.error(f"Error deleting GTTs by IDs: {e}")
        return deleted_ids
