import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/presentation/screens/dashboard/dashboard_screen.dart';
import 'package:mobile/presentation/screens/news/ai_news_screen.dart';
import 'package:mobile/presentation/screens/risk/ai_risk_command_center_screen.dart';
import 'package:mobile/presentation/screens/sentinel/ai_sentinel_screen.dart';
import 'package:mobile/presentation/screens/settings/settings_screen.dart';

void main() {
  group('Stage-14H Verified Feature Navigation Integration', () {
    testWidgets(
      'SettingsScreen -> AI Risk Command Center opens AiRiskCommandCenterScreen and pops back cleanly',
      (tester) async {
        await tester.pumpWidget(const MaterialApp(home: SettingsScreen()));
        await tester.pump();

        final tile = find.text('AI Risk Command Center');
        expect(tile, findsOneWidget);
        await tester.ensureVisible(tile);
        await tester.tap(tile);
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.byType(AiRiskCommandCenterScreen), findsOneWidget);

        await tester.tap(find.byType(BackButton));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));

        expect(find.byType(SettingsScreen), findsOneWidget);
        expect(find.byType(AiRiskCommandCenterScreen), findsNothing);
      },
    );

    testWidgets(
      'DashboardScreen -> AI Sentinel opens AiSentinelScreen and pops back cleanly',
      (tester) async {
        await tester.pumpWidget(
          MaterialApp(home: DashboardScreen(onNavigate: (_) {})),
        );
        await tester.pump();

        final btn = find.byTooltip('AI Sentinel');
        expect(btn, findsOneWidget);
        await tester.tap(btn);
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.byType(AiSentinelScreen), findsOneWidget);

        await tester.tap(find.byType(BackButton));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));

        expect(find.byType(DashboardScreen), findsOneWidget);
        expect(find.byType(AiSentinelScreen), findsNothing);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump(const Duration(seconds: 10));
      },
    );

    testWidgets(
      'DashboardScreen -> AI News opens AiNewsScreen and pops back cleanly',
      (tester) async {
        await tester.pumpWidget(
          MaterialApp(home: DashboardScreen(onNavigate: (_) {})),
        );
        await tester.pump();

        final btn = find.byTooltip('AI News');
        expect(btn, findsOneWidget);
        await tester.tap(btn);
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.byType(AiNewsScreen), findsOneWidget);

        await tester.tap(find.byType(BackButton));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));

        expect(find.byType(DashboardScreen), findsOneWidget);
        expect(find.byType(AiNewsScreen), findsNothing);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump(const Duration(seconds: 10));
      },
    );

    testWidgets(
      'QuantLabScreen and AiForensicsScreen are linked from Settings (Stage-15C)',
      (tester) async {
        await tester.pumpWidget(const MaterialApp(home: SettingsScreen()));
        await tester.pump();
        expect(find.text('Quant Lab'), findsOneWidget);
        expect(find.text('AI Forensics'), findsOneWidget);

        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump(const Duration(seconds: 10));
      },
    );
  });
}
