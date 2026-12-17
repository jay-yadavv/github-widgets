class GithubWidgets < Formula
  desc "Fast cross-platform developer Impact Score and multi-forge activity CLI"
  homepage "https://github.com/jay-yadavv/github-widgets"
  url "https://github.com/jay-yadavv/github-widgets/archive/refs/tags/v2.0.0.tar.gz"
  license "MIT"

  depends_on "go" => :build

  def install
    system "go", "build", *std_go_args(ldflags: "-s -w"), "./cmd/gw"
    bin.install_symlink bin/"github-widgets" => "gw" if File.exist?(bin/"github-widgets")
  end

  test do
    assert_match "gw ", shell_output("#{bin}/gw version")
  end
end
