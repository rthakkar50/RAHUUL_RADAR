import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/repositories/notification_repository.dart';
import 'package:mobile/presentation/screens/notifications/notification_screen.dart';

class _FakeNotificationRepo extends NotificationRepository {
  final Future<List<NotificationItem>> Function() onFetch;
  int calls = 0;

  _FakeNotificationRepo(this.onFetch);

  @override
  Future<List<NotificationItem>> getNotifications({int limit = 50}) async {
    calls++;
    return onFetch();
  }
}

void main() {
  group('STAGE-09B-2 NotificationRepository', () {
    test('Parses GET /alerts payload and preserves missing timestamp as null', () async {
      final client = MockClient((req) async {
        expect(req.url.path, endsWith('/alerts'));
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'alerts': [
              {
                'id': '1',
                'title': 'Order Executed',
                'message': 'TCS BUY filled',
                'type': 'BUY',
                'timestamp': '2026-12-12 10:15:00',
              },
              {
                'id': '2',
                'title': 'Risk Alert',
                'message': 'Drawdown check ok',
                'type': 'RISK',
              },
            ],
          }),
          200,
        );
      });

      final repo = NotificationRepository(client: client);
      final items = await repo.getNotifications();

      expect(items.length, equals(2));
      expect(items[0].title, equals('Order Executed'));
      expect(items[0].time, equals('2026-12-12 10:15:00'));
      expect(items[1].time, isNull); // not fabricated
    });

    test('Throws explicit error on HTTP 401/500 without fallback data', () async {
      final client = MockClient((req) async => http.Response('err', 401));
      final repo = NotificationRepository(client: client);
      expect(
        repo.getNotifications(),
        throwsA(isA<Exception>()),
      );
    });
  });

  group('STAGE-09B-2 NotificationScreen', () {
    testWidgets('1, 2, 5, 6, 7. Renders verified notifications, filters accurately, handles empty filter & missing timestamp', (tester) async {
      final repo = _FakeNotificationRepo(() async => [
            NotificationItem(
              title: 'RELIANCE Target Hit',
              message: 'Target 1 reached at 2950',
              time: '14:20',
              type: 'TARGET',
              color: NotificationItem.colorForType('TARGET'),
            ),
            NotificationItem(
              title: 'Broker Heartbeat',
              message: 'Connected cleanly',
              time: null,
              type: 'BROKER',
              color: NotificationItem.colorForType('BROKER'),
            ),
          ]);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: NotificationScreen(repository: repo),
        ),
      );
      await tester.pumpAndSettle();

      // No hardcoded sample alerts
      expect(find.textContaining('DIVISLAB'), findsNothing);
      expect(find.textContaining('TVSMOTOR'), findsNothing);
      expect(find.textContaining('DRREDDY'), findsNothing);
      expect(find.text('10 mins ago'), findsNothing);

      // Verified items shown
      expect(find.text('RELIANCE Target Hit'), findsOneWidget);
      expect(find.text('Broker Heartbeat'), findsOneWidget);
      expect(find.text('14:20'), findsOneWidget);

      // Filter by TARGET
      await tester.tap(find.text('TARGET'));
      await tester.pumpAndSettle();
      expect(find.text('RELIANCE Target Hit'), findsOneWidget);
      expect(find.text('Broker Heartbeat'), findsNothing);

      // Filter by SELL -> empty filtered state
      await tester.tap(find.text('SELL'));
      await tester.pumpAndSettle();
      expect(find.text('No SELL notifications.'), findsOneWidget);
    });

    testWidgets('3 & 8. Empty backend list shows empty state and refresh reloads', (tester) async {
      var step = 0;
      final repo = _FakeNotificationRepo(() async {
        step++;
        if (step == 1) return const [];
        return [
          NotificationItem(
            title: 'Fresh Alert',
            message: 'Loaded on refresh',
            type: 'RISK',
            color: NotificationItem.colorForType('RISK'),
          ),
        ];
      });

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: NotificationScreen(repository: repo),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('No notifications yet.'), findsOneWidget);

      await tester.tap(find.byIcon(Icons.refresh));
      await tester.pumpAndSettle();

      expect(repo.calls, equals(2));
      expect(find.text('Fresh Alert'), findsOneWidget);
    });

    testWidgets('4, 10, 11. API failure shows unavailable/error state, Light & Dark themes render without crash', (tester) async {
      final repo = _FakeNotificationRepo(
        () async => throw Exception('Authentication required'),
      );

      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: NotificationScreen(
              key: ValueKey(theme.brightness),
              repository: repo,
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.text('Notifications Unavailable'), findsOneWidget);
        expect(find.text('Authentication required'), findsOneWidget);
        expect(find.text('Retry'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
    });
  });
}
