import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/presentation/screens/orders/order_book_screen.dart';
import 'package:mobile/presentation/screens/orders/order_entry_screen.dart';
import 'package:mobile/presentation/screens/portfolio/ai_portfolio_optimizer_screen.dart';
import 'package:mobile/presentation/screens/portfolio/portfolio_screen.dart';
import 'package:mobile/presentation/screens/risk/risk_screen.dart';
import 'package:mobile/presentation/screens/settings/settings_screen.dart';

void main() {
  group('Stage-14B Navigation & Safety Integration', () {
    testWidgets('SettingsScreen -> Risk Management opens RiskScreen and pops back cleanly', (tester) async {
      await tester.pumpWidget(const MaterialApp(home: SettingsScreen()));
      await tester.pump();

      final tile = find.text('Risk Management');
      await tester.ensureVisible(tile);
      await tester.tap(tile);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));

      expect(find.byType(RiskScreen), findsOneWidget);

      await tester.tap(find.byType(BackButton));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 500));

      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(find.byType(RiskScreen), findsNothing);
    });

    testWidgets('PortfolioScreen -> AI Portfolio Optimizer opens and pops back cleanly', (tester) async {
      await tester.pumpWidget(const MaterialApp(home: PortfolioScreen()));
      await tester.pump();

      final btn = find.byIcon(Icons.auto_graph);
      expect(btn, findsOneWidget);
      await tester.tap(btn);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));

      expect(find.byType(AiPortfolioOptimizerScreen), findsOneWidget);

      await tester.tap(find.byType(BackButton));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 500));

      expect(find.byType(PortfolioScreen), findsOneWidget);
      expect(find.byType(AiPortfolioOptimizerScreen), findsNothing);
    });

    testWidgets('OrderBookScreen -> Order Entry opens with live execution disabled and pops back', (tester) async {
      await tester.pumpWidget(const MaterialApp(home: OrderBookScreen()));
      await tester.pump();

      final btn = find.byIcon(Icons.note_add_outlined);
      expect(btn, findsOneWidget);
      await tester.tap(btn);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));

      expect(find.byType(OrderEntryScreen), findsOneWidget);
      expect(find.text('LIVE EXECUTION DISABLED'), findsOneWidget);
      expect(
        find.textContaining('Live broker order execution is disabled'),
        findsOneWidget,
      );

      await tester.tap(find.byType(BackButton));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 500));

      expect(find.byType(OrderBookScreen), findsOneWidget);
      expect(find.byType(OrderEntryScreen), findsNothing);
    });
  });
}
