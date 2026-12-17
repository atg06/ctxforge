# A user.
module Acme
  class User
    MAX = 5

    def initialize(name)
      @name = name
    end

    # Builds a user.
    def self.build(name)
      new(name)
    end

    def label
      "user:#{@name}"
    end

    class << self
      def meta; end
    end
  end
end
