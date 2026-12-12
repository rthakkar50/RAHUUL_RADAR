import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/fno_model.dart';
import 'package:mobile/data/repositories/fno_repository.dart';
import 'package:mobile/presentation/screens/fno/fno_screen.dart';

class _FakeFnoRepo extends FnoRepository {
  final FnoOverviewModel Function(String symbol) builder;

  _FakeFnoRepo(this.builder);

  @override
  Future<FnoOverviewModel> getFnoOverview({String symbol = 'NIFTY'}) async {
    return builder(symbol);
  }
}

FnoOverviewModel _verifiedOverview({
  String symbol = 'NIFTY',
  bool isStale = false,
}) {
  return FnoOverviewModel(
    symbol: symbol,
    spotPrice: 24120.50,
    pcr: 1.18,
    maxPain: 24100.0,
    expiryDate: '2026-12-17',
    isVerifiedLive: true,
    isSynthetic: false,
    isStale: isStale,
    provider: 'Paytm Money',
    timestamp: '2026-12-12 14:30:00',
    optionChain: [
      const OptionChainStrikeModel(
        strike: 24100,
        callPrice: 185.25,
        callOi: 325000,
        callIv: 15.8,
        callGreeks: OptionGreekModel(
          delta: 0.54,
          gamma: 0.0019,
          theta: -9.5,
          vega: 14.2,
        ),
        putPrice: 162.40,
        putOi: 410000,
        putIv: 16.1,
        putGreeks: OptionGreekModel(delta: -0.46),
        buildupType: 'Long Build-up',
      ),
      const OptionChainStrikeModel(
        strike: 24200,
        // Intentionally missing IV & Greeks to verify N/A rendering
        callPrice: 112.00,
      ),
    ],
  );
}

void main() {
  group('STAGE-09A-2 FnoRepository Validation', () {
    test('Marks unverified/synthetic backend payload as synthetic and preserves null missing fields', () async {
      final client = MockClient((req) async {
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'underlying': 'NIFTY',
            'spotPrice': null,
            'expiry': '28-AUG-2026',
            'strikes': [
              {'strike': 24800, 'callLtp': 120.0},
              {'strike': -100, 'callLtp': 50.0}, // invalid negative strike
            ],
          }),
          200,
        );
      });

      final repo = FnoRepository(client: client);
      final res = await repo.getFnoOverview(symbol: 'NIFTY');

      expect(res.isVerifiedLive, isFalse);
      expect(res.isSynthetic, isTrue);
      expect(res.spotPrice, isNull); // no 24850.0 default
      expect(res.pcr, isNull); // no 1.28 default
      expect(res.maxPain, isNull);
      expect(res.optionChain.length, equals(1)); // negative strike rejected
      expect(res.optionChain.first.callIv, isNull); // no 14.0 default
      expect(res.optionChain.first.callGreeks.delta, isNull); // no 0.50 default
    });

    test('HTTP error returns unavailable model without fabricated defaults', () async {
      final client = MockClient((req) async => http.Response('error', 503));
      final repo = FnoRepository(client: client);
      final res = await repo.getFnoOverview(symbol: 'BANKNIFTY');

      expect(res.isVerifiedLive, isFalse);
      expect(res.spotPrice, isNull);
      expect(res.expiryDate, isNull);
      expect(res.optionChain, isEmpty);
      expect(res.errorMessage, contains('HTTP 503'));
    });
  });

  group('STAGE-09A-2 FnoScreen Real Data & Safety', () {
    testWidgets('1, 4, 11. Valid verified option chain renders real values, missing Greeks show N/A, Watchlist disabled', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: FnoScreen(
            repository: _FakeFnoRepo((s) => _verifiedOverview(symbol: s)),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('NIFTY ₹24100 CE'), findsOneWidget);
      expect(find.textContaining('₹185.25'), findsOneWidget);
      expect(find.textContaining('15.8%'), findsOneWidget);
      expect(find.textContaining('0.54'), findsOneWidget);
      expect(find.textContaining('VERIFIED OPTION CHAIN'), findsOneWidget);

      // Tap Option Chain tab and tap strike 24200 (missing Greeks/IV)
      await tester.tap(find.text('Option Chain'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('₹24200'));
      await tester.pumpAndSettle();

      expect(find.text('NIFTY ₹24200 CE'), findsOneWidget);
      expect(find.text('N/A'), findsWidgets);
      expect(find.textContaining('14.5'), findsNothing);
      expect(find.textContaining('06-AUG-2026'), findsNothing);
      expect(find.textContaining('4.2M'), findsNothing);

      final watchlistBtn = tester.widget<ElevatedButton>(
        find.widgetWithText(ElevatedButton, 'Option Watchlist Unavailable'),
      );
      expect(watchlistBtn.onPressed, isNull);
    });

    testWidgets('2, 3, 5. Synthetic or missing option chain shows OPTION CHAIN UNAVAILABLE without defaults', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: FnoScreen(
            repository: _FakeFnoRepo(
              (s) => FnoOverviewModel(
                symbol: s,
                isVerifiedLive: false,
                isSynthetic: true,
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('OPTION CHAIN UNAVAILABLE'), findsOneWidget);
      expect(find.textContaining('synthetic/unverified'), findsOneWidget);
      expect(find.textContaining('24850'), findsNothing);
      expect(find.textContaining('28-AUG-2026'), findsNothing);
    });

    testWidgets('7 & 12. Strategy Builder shows STRATEGY DATA UNAVAILABLE without static legs or execution', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: FnoScreen(
            repository: _FakeFnoRepo((s) => _verifiedOverview(symbol: s)),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Strategy Builder'));
      await tester.pumpAndSettle();

      expect(find.text('STRATEGY DATA UNAVAILABLE'), findsOneWidget);
      expect(find.text('Bull Call Spread'), findsNothing);
      expect(find.text('Execute Strategy Preview'), findsNothing);
    });

    testWidgets('8, 9, 10. Positions tab shows unavailable by default; separates PAPER vs LIVE and disables Exit', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: FnoScreen(
            repository: _FakeFnoRepo((s) => _verifiedOverview(symbol: s)),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Positions'));
      await tester.tap(find.text('F&O Positions'));
      await tester.pumpAndSettle();

      expect(
        find.text('NO VERIFIED F&O POSITIONS / DATA UNAVAILABLE'),
        findsOneWidget,
      );
      expect(find.text('Exit Position'), findsNothing);

      // Now verify injected PAPER & LIVE positions remain distinguishable and Exit disabled
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: FnoScreen(
            key: const ValueKey('with_positions'),
            repository: _FakeFnoRepo((s) => _verifiedOverview(symbol: s)),
            positionsLoader: () async => const [
              FnoPositionModel(
                symbol: 'NIFTY 24100 CE',
                quantity: 50,
                avgPrice: 120.0,
                ltp: 135.0,
                pnl: 750.0,
                isPaper: true,
              ),
              FnoPositionModel(
                symbol: 'BANKNIFTY 51500 PE',
                quantity: 15,
                avgPrice: 210.0,
                ltp: 195.0,
                pnl: -225.0,
                isPaper: false,
              ),
            ],
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('F&O Positions'));
      await tester.tap(find.text('F&O Positions'));
      await tester.pumpAndSettle();

      expect(find.text('PAPER'), findsOneWidget);
      expect(find.text('LIVE'), findsOneWidget);
      expect(find.text('NIFTY 24100 CE'), findsOneWidget);
      expect(find.text('BANKNIFTY 51500 PE'), findsOneWidget);
      final exitBtns = tester.widgetList<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Exit Position Unavailable'),
      );
      expect(exitBtns.length, equals(2));
      for (final btn in exitBtns) {
        expect(btn.onPressed, isNull);
      }
    });

    testWidgets('13. Light and Dark themes render cleanly with stale banner', (tester) async {
      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: FnoScreen(
              repository: _FakeFnoRepo(
                (s) => _verifiedOverview(symbol: s, isStale: true),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.textContaining('STALE DATA'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
    });
  });
}
