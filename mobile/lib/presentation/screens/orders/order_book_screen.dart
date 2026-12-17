import 'package:flutter/material.dart';
import '../../../data/models/order_model.dart';
import '../../../data/repositories/order_repository.dart';
import 'order_entry_screen.dart';

class OrderBookScreen extends StatefulWidget {
  final OrderRepository? repository;

  const OrderBookScreen({super.key, this.repository});

  @override
  State<OrderBookScreen> createState() => _OrderBookScreenState();
}

class _OrderBookScreenState extends State<OrderBookScreen> with SingleTickerProviderStateMixin {
  late final OrderRepository _repository = widget.repository ?? OrderRepository();
  OrderBookResponseModel? _orderBookResponse;
  List<OrderBookItemModel> _orders = [];
  TradeBookResponseModel? _tradeBookResponse;
  bool _isLoading = false;
  bool _isFetchingBook = false;
  bool _orderBookNetworkError = false;
  String? _orderBookErrorMessage;
  bool _isTradesLoading = false;
  bool _tradeNetworkError = false;
  late TabController _tabController;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 5, vsync: this);
    _fetchBook();
    _fetchTrades();
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  static String _sanitizeErrorMessage(Object error) {
    final raw = error.toString().replaceFirst(RegExp(r'^Exception:\s*'), '').trim();
    if (raw.isEmpty) {
      return 'Unable to reach backend order book service.';
    }
    final firstLine = raw.split('\n').first.trim();
    return firstLine.length > 180 ? '${firstLine.substring(0, 180)}...' : firstLine;
  }

  @visibleForTesting
  static List<OrderBookItemModel> deduplicateOrdersByOrderId(
    List<OrderBookItemModel> orders,
  ) {
    final List<OrderBookItemModel> result = [];
    final Map<String, int> indexByOrderId = {};

    for (final item in orders) {
      final key = item.orderId.trim();
      if (key.isEmpty) {
        result.add(item);
        continue;
      }
      final existingIdx = indexByOrderId[key];
      if (existingIdx == null) {
        indexByOrderId[key] = result.length;
        result.add(item);
      } else {
        final existing = result[existingIdx];
        if (_shouldReplaceDuplicate(existing, item)) {
          result[existingIdx] = item;
        }
      }
    }
    return result;
  }

  static bool _shouldReplaceDuplicate(
    OrderBookItemModel existing,
    OrderBookItemModel candidate,
  ) {
    final existingDt = DateTime.tryParse(existing.timestamp.trim());
    final candidateDt = DateTime.tryParse(candidate.timestamp.trim());
    if (existingDt != null && candidateDt != null) {
      if (candidateDt.isAfter(existingDt)) return true;
      if (candidateDt.isBefore(existingDt)) return false;
    } else if (candidate.timestamp.trim().isNotEmpty && existing.timestamp.trim().isNotEmpty) {
      final cmp = candidate.timestamp.trim().compareTo(existing.timestamp.trim());
      if (cmp > 0) return true;
      if (cmp < 0) return false;
    } else if (candidate.timestamp.trim().isNotEmpty && existing.timestamp.trim().isEmpty) {
      return true;
    }
    return true;
  }

  Future<void> _fetchBook() async {
    if (_isFetchingBook) return;
    _isFetchingBook = true;
    setState(() {
      _isLoading = true;
      _orderBookNetworkError = false;
      _orderBookErrorMessage = null;
    });
    try {
      final resp = await _repository.fetchOrderBookWithStatus();
      if (mounted) {
        setState(() {
          _orderBookResponse = resp;
          _orders = deduplicateOrdersByOrderId(resp.orders);
          _isLoading = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _orderBookResponse = null;
          _orders = const [];
          _orderBookNetworkError = true;
          _orderBookErrorMessage = _sanitizeErrorMessage(e);
          _isLoading = false;
        });
      }
    } finally {
      _isFetchingBook = false;
    }
  }

  Future<void> _fetchTrades() async {
    setState(() {
      _isTradesLoading = true;
      _tradeNetworkError = false;
    });
    try {
      final res = await _repository.fetchTradeBook();
      if (mounted) {
        setState(() {
          _tradeBookResponse = res;
          _isTradesLoading = false;
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          _tradeBookResponse = null;
          _tradeNetworkError = true;
          _isTradesLoading = false;
        });
      }
    }
  }

  void _refreshAll() {
    _fetchBook();
    _fetchTrades();
  }

  bool _isOpenStatus(String status) {
    final s = status.toUpperCase();
    return s == 'OPEN' || s == 'PENDING' || s == 'TRIGGER_PENDING' || s == 'PARTIALLY_FILLED';
  }

  bool _isCompletedStatus(String status) {
    final s = status.toUpperCase();
    return s == 'COMPLETE' || s == 'COMPLETED' || s == 'EXECUTED';
  }

  bool _isCancelledStatus(String status) {
    final s = status.toUpperCase();
    return s == 'CANCELLED';
  }

  bool _isRejectedStatus(String status) {
    final s = status.toUpperCase();
    return s == 'REJECTED';
  }

  bool _isNeedsReviewStatus(String status) {
    return !_isOpenStatus(status) &&
        !_isCompletedStatus(status) &&
        !_isCancelledStatus(status) &&
        !_isRejectedStatus(status);
  }

  String _formatQty(int? qty) {
    if (qty == null) return '—';
    return '$qty';
  }

  String _formatOrderPrice(OrderBookItemModel item) {
    if (item.orderType.toUpperCase() == 'MARKET' && item.price == 0.0) {
      return 'Order Price: MARKET';
    }
    return 'Order Price: ₹${item.price}';
  }

  String _formatAvgPrice(double? avgPrice) {
    if (avgPrice == null) return '—';
    return '₹$avgPrice';
  }

  String _getDisplayStatus(OrderBookItemModel item) {
    if (_isNeedsReviewStatus(item.status)) {
      if (item.rawStatus != null && item.rawStatus!.isNotEmpty) {
        return item.rawStatus!;
      }
      return item.status;
    }
    return item.status;
  }

  Color _statusColor(String status) {
    final s = status.toUpperCase();
    if (s == 'COMPLETE' || s == 'COMPLETED' || s == 'EXECUTED') {
      return Colors.greenAccent;
    }
    if (s == 'REJECTED') {
      return Colors.redAccent;
    }
    if (s == 'CANCELLED') {
      return Colors.orangeAccent;
    }
    if (s == 'OPEN' || s == 'PENDING' || s == 'TRIGGER_PENDING' || s == 'PARTIALLY_FILLED') {
      return Colors.amberAccent;
    }
    return Colors.amber;
  }

  Widget _buildActionBadge(String rawAction) {
    final action = rawAction.toUpperCase().trim();
    final Color textColor;
    final Color bgColor;
    final String label;

    if (action == 'BUY') {
      textColor = Colors.greenAccent;
      bgColor = Colors.greenAccent.withValues(alpha: 0.2);
      label = 'BUY';
    } else if (action == 'SELL') {
      textColor = Colors.redAccent;
      bgColor = Colors.redAccent.withValues(alpha: 0.2);
      label = 'SELL';
    } else {
      textColor = Colors.white70;
      bgColor = Colors.white24;
      label = action.isNotEmpty ? action : 'UNKNOWN';
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        color: bgColor,
        borderRadius: BorderRadius.circular(6),
      ),
      child: Text(
        label,
        style: TextStyle(
          color: textColor,
          fontWeight: FontWeight.bold,
          fontSize: 11,
        ),
      ),
    );
  }

  Widget _buildStatusTrailing(OrderBookItemModel item) {
    final displayStatus = _getDisplayStatus(item);
    final isNeedsReview = _isNeedsReviewStatus(item.status);

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.end,
      children: [
        Text(
          displayStatus,
          style: TextStyle(
            color: _statusColor(item.status),
            fontWeight: FontWeight.bold,
            fontSize: 12,
          ),
        ),
        if (isNeedsReview && item.rawStatus != null && item.rawStatus!.isNotEmpty && item.rawStatus != displayStatus)
          Text(
            'Raw: ${item.rawStatus}',
            style: const TextStyle(color: Colors.white38, fontSize: 10),
          )
        else if (isNeedsReview && displayStatus != 'UNKNOWN')
          const Text(
            'UNKNOWN',
            style: TextStyle(color: Colors.white38, fontSize: 10),
          ),
      ],
    );
  }

  Widget _buildOrderCard(OrderBookItemModel item) {
    final isNeedsReview = _isNeedsReviewStatus(item.status);

    return Card(
      color: const Color(0xFF161B22),
      margin: const EdgeInsets.only(bottom: 12),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(
          color: isNeedsReview ? Colors.amberAccent.withValues(alpha: 0.3) : Colors.white10,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Row(
                  children: [
                    _buildActionBadge(item.action),
                    const SizedBox(width: 8),
                    Text(
                      item.symbol,
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.bold,
                        fontSize: 15,
                      ),
                    ),
                    if (item.orderType.isNotEmpty) ...[
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1),
                        decoration: BoxDecoration(
                          color: Colors.white10,
                          borderRadius: BorderRadius.circular(4),
                        ),
                        child: Text(
                          item.orderType,
                          style: const TextStyle(color: Colors.white60, fontSize: 10),
                        ),
                      ),
                    ],
                  ],
                ),
                _buildStatusTrailing(item),
              ],
            ),
            const SizedBox(height: 10),
            Text(
              'Requested: ${item.quantity} • Filled: ${_formatQty(item.filledQty)} • Pending: ${_formatQty(item.pendingQty)}',
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            const SizedBox(height: 4),
            Text(
              '${_formatOrderPrice(item)} • Avg Fill Price: ${_formatAvgPrice(item.averagePrice)}',
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            const SizedBox(height: 4),
            Text(
              'Order ID: ${item.orderId.isNotEmpty ? item.orderId : '—'}${item.timestamp.isNotEmpty ? ' • Time: ${item.timestamp}' : ''}',
              style: const TextStyle(color: Colors.white38, fontSize: 11),
            ),
          ],
        ),
      ),
    );
  }

  Widget? _buildOrderBookGateState() {
    final resp = _orderBookResponse;
    if (_orderBookNetworkError || resp == null) {
      return _buildOrderBookStatusCard(
        icon: Icons.cloud_off_rounded,
        color: Colors.redAccent,
        title: 'Unable to load live order book',
        subtitle: _orderBookErrorMessage ?? 'Network or API error occurred. Tap retry to reconnect.',
      );
    }

    final status = (resp.status ?? '').toUpperCase();
    final msg = resp.message ?? '';
    final msgLower = msg.toLowerCase();

    if (status == 'BROKER_UNCONFIGURED') {
      return _buildOrderBookStatusCard(
        icon: Icons.link_off_rounded,
        color: Colors.amberAccent,
        title: 'Paytm Money is not connected',
        subtitle: msg.isNotEmpty ? msg : 'Configure broker credentials to view live orders.',
      );
    }

    if (status == 'BROKER_AUTH_ERROR' &&
        (msgLower.contains('401') || msgLower.contains('expired'))) {
      return _buildOrderBookStatusCard(
        icon: Icons.lock_clock_rounded,
        color: Colors.orangeAccent,
        title: 'Paytm session token expired (HTTP 401)',
        subtitle:
            'Backend API authentication is active, but your Paytm broker session expired. Reconnect Paytm to view live orders.',
      );
    }

    if (status == 'BROKER_AUTH_ERROR' || resp.isDisconnected || resp.isConnectionUnknown) {
      return _buildOrderBookStatusCard(
        icon: Icons.lock_outline_rounded,
        color: Colors.amberAccent,
        title: resp.isDisconnected && status != 'BROKER_AUTH_ERROR'
            ? 'Paytm Money broker disconnected'
            : 'Paytm Money authentication required',
        subtitle: msg.isNotEmpty
            ? msg
            : 'Reconnect your Paytm Money broker session to view live orders.',
      );
    }

    if (status == 'BROKER_ERROR') {
      return _buildOrderBookStatusCard(
        icon: Icons.error_outline_rounded,
        color: Colors.redAccent,
        title: 'Live broker order book error',
        subtitle: msg.isNotEmpty ? msg : 'Broker provider error occurred. Tap retry to try again.',
      );
    }

    return null;
  }

  Widget _buildOrderBookStatusCard({
    required IconData icon,
    required Color color,
    required String title,
    required String subtitle,
  }) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, color: color, size: 42),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.bold,
                fontSize: 15,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              subtitle,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Colors.grey, fontSize: 12),
            ),
            const SizedBox(height: 16),
            ElevatedButton.icon(
              onPressed: _isLoading ? null : _fetchBook,
              icon: const Icon(Icons.refresh, size: 16),
              label: const Text('Retry Connection'),
            ),
          ],
        ),
      ),
    );
  }

  Widget? _buildDegradedProviderBanner() {
    final resp = _orderBookResponse;
    if (resp == null || resp.providerHealth != 'DEGRADED') {
      return null;
    }
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: Colors.amberAccent.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: Colors.amberAccent.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          const Icon(Icons.warning_amber_rounded, color: Colors.amberAccent, size: 16),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              resp.message?.isNotEmpty == true
                  ? 'Provider degraded: ${resp.message}'
                  : 'Live broker provider health is degraded.',
              style: const TextStyle(color: Colors.amberAccent, fontSize: 11),
            ),
          ),
        ],
      ),
    );
  }

  Widget _wrapWithDegradedBanner(Widget child) {
    final banner = _buildDegradedProviderBanner();
    if (banner == null) return child;
    return Column(
      children: [
        banner,
        Expanded(child: child),
      ],
    );
  }

  Widget _buildOpenOrdersTab() {
    final gate = _buildOrderBookGateState();
    if (gate != null) return gate;

    final openOrders = _orders.where((o) => _isOpenStatus(o.status)).toList();
    final needsReviewOrders = _orders.where((o) => _isNeedsReviewStatus(o.status)).toList();

    if (openOrders.isEmpty && needsReviewOrders.isEmpty) {
      return _wrapWithDegradedBanner(
        const Center(
          child: Text('No open orders found in order book.', style: TextStyle(color: Colors.grey)),
        ),
      );
    }

    return _wrapWithDegradedBanner(
      ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (openOrders.isNotEmpty) ...[
            ...openOrders.map(_buildOrderCard),
          ],
          if (needsReviewOrders.isNotEmpty) ...[
            Padding(
              padding: EdgeInsets.only(top: openOrders.isNotEmpty ? 16 : 0, bottom: 12),
              child: Row(
                children: [
                  const Icon(Icons.warning_amber_rounded, color: Colors.amberAccent, size: 18),
                  const SizedBox(width: 8),
                  const Text(
                    'Needs Review',
                    style: TextStyle(
                      color: Colors.amberAccent,
                      fontWeight: FontWeight.bold,
                      fontSize: 14,
                    ),
                  ),
                  const SizedBox(width: 8),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                    decoration: BoxDecoration(
                      color: Colors.amberAccent.withValues(alpha: 0.2),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Text(
                      '${needsReviewOrders.length}',
                      style: const TextStyle(
                        color: Colors.amberAccent,
                        fontWeight: FontWeight.bold,
                        fontSize: 11,
                      ),
                    ),
                  ),
                ],
              ),
            ),
            ...needsReviewOrders.map(_buildOrderCard),
          ],
        ],
      ),
    );
  }

  Widget _buildCompletedOrdersTab() {
    final gate = _buildOrderBookGateState();
    if (gate != null) return gate;

    final completedOrders = _orders.where((o) => _isCompletedStatus(o.status)).toList();

    if (completedOrders.isEmpty) {
      return _wrapWithDegradedBanner(
        const Center(
          child: Text('No completed orders found in order book.', style: TextStyle(color: Colors.grey)),
        ),
      );
    }

    return _wrapWithDegradedBanner(
      ListView.builder(
        padding: const EdgeInsets.all(16),
        itemCount: completedOrders.length,
        itemBuilder: (ctx, i) => _buildOrderCard(completedOrders[i]),
      ),
    );
  }

  Widget _buildCancelledOrdersTab() {
    final gate = _buildOrderBookGateState();
    if (gate != null) return gate;

    final cancelledOrders = _orders.where((o) => _isCancelledStatus(o.status)).toList();

    if (cancelledOrders.isEmpty) {
      return _wrapWithDegradedBanner(
        const Center(
          child: Text('No cancelled orders found in order book.', style: TextStyle(color: Colors.grey)),
        ),
      );
    }

    return _wrapWithDegradedBanner(
      ListView.builder(
        padding: const EdgeInsets.all(16),
        itemCount: cancelledOrders.length,
        itemBuilder: (ctx, i) => _buildOrderCard(cancelledOrders[i]),
      ),
    );
  }

  Widget _buildRejectedOrdersTab() {
    final gate = _buildOrderBookGateState();
    if (gate != null) return gate;

    final rejectedOrders = _orders.where((o) => _isRejectedStatus(o.status)).toList();

    if (rejectedOrders.isEmpty) {
      return _wrapWithDegradedBanner(
        const Center(
          child: Text('No rejected orders found in order book.', style: TextStyle(color: Colors.grey)),
        ),
      );
    }

    return _wrapWithDegradedBanner(
      ListView.builder(
        padding: const EdgeInsets.all(16),
        itemCount: rejectedOrders.length,
        itemBuilder: (ctx, i) => _buildOrderCard(rejectedOrders[i]),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B0E14),
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: const LinearGradient(colors: [Colors.amber, Colors.deepOrange]),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(Icons.receipt_long, color: Colors.black, size: 18),
            ),
            const SizedBox(width: 8),
            const Expanded(
              child: Text(
                'Institutional Order & Trade Terminal',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.note_add_outlined),
            tooltip: 'Order Entry',
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(
                builder: (_) => const OrderEntryScreen(),
              ),
            ),
          ),
          IconButton(icon: const Icon(Icons.refresh), onPressed: _refreshAll),
        ],
        bottom: TabBar(
          controller: _tabController,
          isScrollable: true,
          tabs: const [
            Tab(text: 'Open Orders'),
            Tab(text: 'Completed Orders'),
            Tab(text: 'Cancelled Orders'),
            Tab(text: 'Rejected Orders'),
            Tab(text: 'Trade Book'),
          ],
        ),
      ),
      body: _isLoading
          ? const Center(child: CircularProgressIndicator(color: Colors.amberAccent))
          : TabBarView(
              controller: _tabController,
              children: [
                _buildOpenOrdersTab(),
                _buildCompletedOrdersTab(),
                _buildCancelledOrdersTab(),
                _buildRejectedOrdersTab(),
                _buildTradeBookTab(),
              ],
            ),
    );
  }

  Widget _buildTradeBookTab() {
    if (_isTradesLoading) {
      return const Center(child: CircularProgressIndicator(color: Colors.amberAccent));
    }

    final resp = _tradeBookResponse;
    if (_tradeNetworkError || resp == null || resp.status == 'BROKER_ERROR') {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('Unable to load trade book', style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 15)),
            SizedBox(height: 6),
            Text('Broker or API error occurred. Tap refresh to retry.', style: TextStyle(color: Colors.grey, fontSize: 12)),
          ],
        ),
      );
    }

    if (resp.isBrokerUnconfigured) {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('Paytm Money is not connected', style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 15)),
            SizedBox(height: 6),
            Text('Configure broker credentials to view live trades.', style: TextStyle(color: Colors.grey, fontSize: 12)),
          ],
        ),
      );
    }

    if (resp.isBrokerAuthError || !resp.brokerConnected) {
      return const Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('Paytm Money authentication required', style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 15)),
            SizedBox(height: 6),
            Text('Reconnect your broker session to view live trades.', style: TextStyle(color: Colors.grey, fontSize: 12)),
          ],
        ),
      );
    }

    final trades = resp.trades;
    if (trades.isEmpty) {
      return const Center(
        child: Text('No trades found', style: TextStyle(color: Colors.grey)),
      );
    }

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: trades.length,
      itemBuilder: (ctx, i) {
        final t = trades[i];
        final isBuy = t.txnType.toUpperCase() == 'BUY';
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14), side: BorderSide(color: Colors.amberAccent.withValues(alpha: 0.3))),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Row(
                      children: [
                        Text(t.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                        const SizedBox(width: 8),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(color: (isBuy ? Colors.greenAccent : Colors.redAccent).withValues(alpha: 0.2), borderRadius: BorderRadius.circular(4)),
                          child: Text(t.txnType.toUpperCase(), style: TextStyle(color: isBuy ? Colors.greenAccent : Colors.redAccent, fontWeight: FontWeight.bold, fontSize: 10)),
                        ),
                      ],
                    ),
                    Text('₹${t.tradePrice}', style: const TextStyle(color: Colors.greenAccent, fontWeight: FontWeight.bold, fontSize: 14)),
                  ],
                ),
                const SizedBox(height: 8),
                Text('Qty: ${t.quantity} • Trade No: ${t.tradeNo} • Order No: ${t.orderNo}', style: const TextStyle(color: Colors.white70, fontSize: 12)),
                if (t.tradeTime.isNotEmpty)
                  Text('Executed: ${t.tradeTime}', style: const TextStyle(color: Colors.white38, fontSize: 11)),
              ],
            ),
          ),
        );
      },
    );
  }
}
