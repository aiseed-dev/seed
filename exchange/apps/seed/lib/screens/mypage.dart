// SPDX-License-Identifier: AGPL-3.0-or-later
import 'package:core/core.dart';
import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

/// マイページ(docs/04)。申込み一覧への導線+ログイン状態の管理。
/// 出品管理・評価・貢献タブは以降のフェーズで拡充する。
class MyPageScreen extends StatefulWidget {
  const MyPageScreen({super.key});

  @override
  State<MyPageScreen> createState() => _MyPageScreenState();
}

class _MyPageScreenState extends State<MyPageScreen> {
  Me? _me;

  @override
  void initState() {
    super.initState();
    Session.instance.addListener(_onSession);
    _loadMe();
  }

  Future<void> _loadMe() async {
    if (!Session.instance.isLoggedIn) return;
    try {
      final me = await ApiClient.i.fetchMe();
      if (mounted) setState(() => _me = me);
    } on ApiException {
      // プロフィール取得失敗は致命的でないので黙って続行
    }
  }

  @override
  void dispose() {
    Session.instance.removeListener(_onSession);
    super.dispose();
  }

  void _onSession() {
    if (mounted) {
      setState(() {
        if (!Session.instance.isLoggedIn) _me = null;
      });
      _loadMe();
    }
  }

  @override
  Widget build(BuildContext context) {
    final session = Session.instance;
    return Scaffold(
      appBar: AppBar(title: const Text('マイページ')),
      body: !session.isLoggedIn
          ? Center(
              child: FilledButton(
                onPressed: () => context.go('/login'),
                child: const Text('ログインする'),
              ),
            )
          : ListView(
              children: [
                ListTile(
                  leading: const Icon(Icons.swap_horiz, color: SeedColors.green),
                  title: const Text('申込み(申込んだ・受けた)'),
                  onTap: () => context.go('/requests'),
                ),
                const ListTile(
                  leading: Icon(Icons.grass, color: SeedColors.disabled),
                  title: Text('出品管理(準備中)'),
                ),
                const ListTile(
                  leading: Icon(Icons.star_border, color: SeedColors.disabled),
                  title: Text('評価(準備中)'),
                ),
                ListTile(
                  leading:
                      const Icon(Icons.menu_book, color: SeedColors.green),
                  title: const Text('辞典への貢献'),
                  onTap: () => _showContributions(context),
                ),
                if (_me?.isEditor ?? false)
                  ListTile(
                    leading: const Icon(Icons.fact_check_outlined,
                        color: SeedColors.green),
                    title: const Text('編集提案の承認(editor)'),
                    onTap: () => context.go('/editor/revisions'),
                  ),
                const Divider(),
                ListTile(
                  leading: const Icon(Icons.logout, color: SeedColors.disabled),
                  title: const Text('ログアウト'),
                  onTap: () {
                    session.logout();
                    ScaffoldMessenger.of(context).showSnackBar(
                      const SnackBar(content: Text('ログアウトしました')),
                    );
                  },
                ),
              ],
            ),
    );
  }

  Future<void> _showContributions(BuildContext context) async {
    const labels = {'pending': '承認待ち', 'approved': '公開中', 'rejected': '見送り'};
    List<RevisionSummary> revisions;
    try {
      revisions = await ApiClient.i.fetchMyRevisions();
    } on ApiException {
      revisions = [];
    }
    if (!context.mounted) return;
    showModalBottomSheet<void>(
      context: context,
      builder: (context) => revisions.isEmpty
          ? const SizedBox(
              height: 160,
              child: Center(child: Text('まだ貢献はありません')),
            )
          : ListView(
              children: [
                for (final revision in revisions)
                  ListTile(
                    title: Text(revision.editSummary ?? '(概要なし)'),
                    subtitle: revision.reviewNote != null
                        ? Text('理由: ${revision.reviewNote}')
                        : null,
                    trailing: Text(
                      labels[revision.status] ?? revision.status,
                      style: const TextStyle(color: SeedColors.green),
                    ),
                  ),
              ],
            ),
    );
  }
}
