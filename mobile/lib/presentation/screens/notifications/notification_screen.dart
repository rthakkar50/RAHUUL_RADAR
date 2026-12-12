import 'package:flutter/material.dart';
import '../../../data/repositories/notification_repository.dart';

class NotificationScreen extends StatefulWidget {
  final NotificationRepository? repository;

  const NotificationScreen({super.key, this.repository});

  @override
  State<NotificationScreen> createState() => _NotificationScreenState();
}

class _NotificationScreenState extends State<NotificationScreen> {
  late final NotificationRepository _repository =
      widget.repository ?? NotificationRepository();

  String _filter = 'ALL';
  List<NotificationItem> _notifications = const [];
  bool _isLoading = false;
  bool _isFetching = false;
  String? _error;

  static const List<String> _filters = [
    'ALL',
    'BUY',
    'SELL',
    'TARGET',
    'SL',
    'RISK',
    'BROKER',
  ];

  @override
  void initState() {
    super.initState();
    _fetchNotifications();
  }

  Future<void> _fetchNotifications() async {
    if (_isFetching) return;
    _isFetching = true;

    setState(() {
      _isLoading = true;
      _error = null;
    });

    try {
      final items = await _repository.getNotifications();
      if (!mounted) return;
      setState(() {
        _notifications = items;
        _isLoading = false;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString().replaceFirst('Exception: ', '');
        _isLoading = false;
      });
    } finally {
      _isFetching = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final filtered = _notifications.where((n) {
      if (_filter == 'ALL') return true;
      return n.type.toUpperCase() == _filter;
    }).toList();

    return Scaffold(
      backgroundColor: theme.scaffoldBackgroundColor,
      appBar: AppBar(
        backgroundColor: theme.scaffoldBackgroundColor,
        title: const Text(
          'Notification Center',
          style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: 'Refresh Notifications',
            onPressed: _isLoading ? null : _fetchNotifications,
          ),
        ],
      ),
      body: Column(
        children: [
          _buildFilterChips(theme),
          Expanded(child: _buildBody(theme, filtered)),
        ],
      ),
    );
  }

  Widget _buildBody(ThemeData theme, List<NotificationItem> filtered) {
    final colors = theme.colorScheme;

    if (_isLoading && _notifications.isEmpty) {
      return const Center(child: CircularProgressIndicator());
    }

    if (_error != null && _notifications.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.cloud_off_outlined, size: 36, color: colors.error),
              const SizedBox(height: 12),
              Text(
                'Notifications Unavailable',
                style: TextStyle(
                  color: colors.onSurface,
                  fontWeight: FontWeight.bold,
                  fontSize: 15,
                ),
              ),
              const SizedBox(height: 6),
              Text(
                _error!,
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.7),
                  fontSize: 12,
                ),
              ),
              const SizedBox(height: 14),
              FilledButton.icon(
                onPressed: _isLoading ? null : _fetchNotifications,
                icon: const Icon(Icons.refresh, size: 16),
                label: const Text('Retry'),
              ),
            ],
          ),
        ),
      );
    }

    if (_notifications.isEmpty) {
      return RefreshIndicator(
        onRefresh: _fetchNotifications,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            SizedBox(
              height: 260,
              child: Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(
                      Icons.notifications_none,
                      size: 36,
                      color: colors.onSurface.withValues(alpha: 0.45),
                    ),
                    const SizedBox(height: 10),
                    Text(
                      'No notifications yet.',
                      style: TextStyle(
                        color: colors.onSurface,
                        fontWeight: FontWeight.w600,
                        fontSize: 14,
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      );
    }

    if (filtered.isEmpty) {
      return RefreshIndicator(
        onRefresh: _fetchNotifications,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            SizedBox(
              height: 260,
              child: Center(
                child: Text(
                  'No $_filter notifications.',
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.7),
                    fontSize: 13,
                  ),
                ),
              ),
            ),
          ],
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _fetchNotifications,
      child: ListView.builder(
        padding: const EdgeInsets.all(16),
        itemCount: filtered.length,
        itemBuilder: (ctx, i) => _buildCard(theme, filtered[i]),
      ),
    );
  }

  Widget _buildFilterChips(ThemeData theme) {
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final hasItems = _notifications.isNotEmpty;

    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      child: Row(
        children: _filters.map((f) {
          final isSel = _filter == f;
          return Padding(
            padding: const EdgeInsets.only(right: 8.0),
            child: ChoiceChip(
              label: Text(f),
              selected: hasItems && isSel,
              selectedColor: colors.primary,
              backgroundColor: theme.cardColor,
              labelStyle: TextStyle(
                color: !hasItems
                    ? colors.onSurface.withValues(alpha: 0.35)
                    : (isSel
                          ? (isDark ? Colors.black : Colors.white)
                          : colors.onSurface.withValues(alpha: 0.8)),
                fontSize: 11,
                fontWeight: FontWeight.w600,
              ),
              onSelected: hasItems
                  ? (val) {
                      if (val) setState(() => _filter = f);
                    }
                  : null,
            ),
          );
        }).toList(),
      ),
    );
  }

  Widget _buildCard(ThemeData theme, NotificationItem item) {
    final colors = theme.colorScheme;
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: item.color.withValues(alpha: 0.35)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: item.color.withValues(alpha: 0.15),
              shape: BoxShape.circle,
            ),
            child: Icon(
              Icons.notifications_active,
              color: item.color,
              size: 18,
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Expanded(
                      child: Text(
                        item.title,
                        style: TextStyle(
                          color: colors.onSurface,
                          fontWeight: FontWeight.bold,
                          fontSize: 13,
                        ),
                      ),
                    ),
                    if (item.time != null) ...[
                      const SizedBox(width: 8),
                      Text(
                        item.time!,
                        style: TextStyle(
                          color: colors.onSurface.withValues(alpha: 0.6),
                          fontSize: 10,
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  item.message,
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.78),
                    fontSize: 11,
                    height: 1.3,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
